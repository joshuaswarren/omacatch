"""The main window: centered writing column, drawers, header bar, status bar.

Layout: flat Adw.HeaderBar on top; the middle is [left note-list drawer |
centered writing column (TagPillBar + scrolled editor + preview)] |
[right action drawer]; a bottom status bar with live word/char counts,
sync state, and the syntax badge.

Keys: everything is Ctrl-modified (keys.resolve) and works from any focus —
bare j/k/f/e/Delete never hijack typing. Ctrl+1 toggles the left drawer,
Ctrl+2 the action drawer, Ctrl+Shift+F focus mode (chrome hidden),
Ctrl+, settings, Ctrl+W closes the window (service stays resident). Launch-to-type: on present, the last active note reopens
if touched within the configured timeout, else a fresh blank note; empty
never-typed notes are cleaned up on switch/close/timeout.
"""

from __future__ import annotations

import time

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gdk, GLib, Gtk

from . import keys, launch, theme
from .actions import ActionRunner
from .editor import Editor
from .history import HistoryDialog
from .paths import db_path, sync_config
from .preview import PreviewPane
from .sync_scheduler import SyncScheduler
from .store import ARCHIVE, INBOX, Store, TRASH

DEFAULT_W, DEFAULT_H = 1000, 700
MIN_W, MIN_H = 360, 400


class MainWindow(Gtk.ApplicationWindow):
    def __init__(self, app, store: Store, resident: bool = False):
        super().__init__(application=app, title="Omacatch")
        self.set_default_size(DEFAULT_W, DEFAULT_H)
        self.set_size_request(MIN_W, MIN_H)
        self.resident = resident
        self.store = store
        self.cfg = self._load_cfg()
        ui = self.cfg.get("ui") or {}
        self.new_note_timeout = launch.timeout_from_config(
            ui.get("new_note_after_seconds"))
        self.current_note_id: str | None = None

        # editor + preview column
        self.editor = Editor(store)
        self.editor.on_save = self._on_editor_save
        self.editor.on_counts = self._on_counts
        self.preview = PreviewPane()
        self.preview.set_visible(False)
        self.editor.preview = self.preview

        # drawers + column
        self.list = NoteList(store, self.open_note)
        self.action_list = ActionDrawer(store, self._run_action_by_id)

        # the COMPLETE NoteList (search + tag filter + list) goes into the
        # drawer — its listbox is already parented inside the NoteList
        self.left_revealer = self._drawer(self.list, "drawer",
                                          ui.get("left_drawer", False))
        right = Gtk.ScrolledWindow(child=self.action_list.listbox)
        right.set_vexpand(True)
        self.right_revealer = self._drawer(right, "drawer-right",
                                           ui.get("right_drawer", False))

        self._column = self._writing_column()
        self.header = self._header_bar()
        self.statusbar = self._status_bar()

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        root.append(self.header)
        middle = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0,
                         vexpand=True)
        middle.append(self.left_revealer)
        middle.append(self._column)
        middle.append(self.right_revealer)
        root.append(middle)
        root.append(self.statusbar)
        self.set_child(root)

        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_key)
        self.add_controller(key)
        self.connect("close-request", self._on_close_request)

        css = Gtk.CssProvider()
        css.load_from_data(theme.theme_css().encode())
        Gtk.StyleContext.add_provider_for_display(
            self.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        theme.ThemeWatcher(css, lambda: None)

        self.sync = None
        sync = sync_config()
        if sync:
            from gi.repository import GLib

            self.sync = SyncScheduler(store, sync,
                                      on_state=self._sync_state, glib=GLib,
                                      export_bundle=_export_off_main)
            self.editor.on_save = self.sync.note_saved
        self.apply_ui_config()
        self.reload_actions()
        self.reload_workspaces()

    # -- launch-to-type ---------------------------------------------------

    def _on_close_request(self, *_):
        self.store.purge_empty_notes_async()
        if self.resident:
            self.set_visible(False)  # the service stays; the window hides
            return True  # swallow the close so the window object survives
        return False  # allow the close

    def reactivate(self):
        """Launch or re-activation: reuse the last active note within the
        timeout, else a fresh blank note; focus, always."""
        timeout = self.new_note_timeout
        last = self.store.latest_active()
        age = (time.time() - last["accessed"]) if last else None
        pending_id = self.store.latest_pending()
        if last is None and pending_id is not None:
            # Typed text still in flight: the row reads empty but is not.
            self.open_note(pending_id)
        elif launch.should_reuse(timeout, age) and last:
            self.open_note(last["id"])
        else:
            self.store.purge_empty_notes_async()
            note_id = self.store.create_note_async()
            self.open_note(note_id)
        # The list rebuild (query + row widgets) follows the raise by a frame.
        GLib.idle_add(self.list.reload, self.list.search.get_text())
        GLib.idle_add(self.editor.view.grab_focus)
        GLib.idle_add(self._refresh_counts)

    def _switch_note(self, note_id: str | None):
        """Switch away from the current note: empty never-typed notes die."""
        if self.current_note_id and self.current_note_id != note_id:
            if launch.is_untyped(self.editor._text()):
                self.store.purge_empty_notes_async(keep_id=note_id)
                GLib.idle_add(self.list.reload, self.list.search.get_text())

    def open_note(self, note_id: str) -> None:
        self._switch_note(note_id)
        self.current_note_id = note_id
        self.editor.open(note_id)
        self.tagbar.set_note(note_id)
        self.list.select(note_id)

    # -- layout -----------------------------------------------------------

    def _drawer(self, child, css, visible):
        revealer = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_LEFT
                                if css == "drawer" else
                                Gtk.RevealerTransitionType.SLIDE_RIGHT,
                                reveal_child=visible, transition_duration=180)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=[css])
        box.set_size_request(240, -1)
        box.append(child)
        revealer.set_child(box)
        return revealer

    def _writing_column(self):
        self.tagbar = TagPillBar(self.store, lambda: self.editor.note_id)
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0,
                         css_classes=["text-column"], hexpand=True,
                         valign=Gtk.Align.FILL)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0,
                        halign=Gtk.Align.CENTER, vexpand=True)
        inner.set_size_request(min(int((self.cfg.get("ui") or {}).get(
            "column_width", 740)), 740), -1)
        inner.append(self.tagbar)
        inner.append(self.editor)
        inner.append(self.preview)
        column.append(inner)
        return column

    def _header_bar(self):
        header = Gtk.HeaderBar()
        self.list_toggle = header_toggle("List", self._toggle_list, "drawer")
        new_btn = Gtk.Button(label="New note")
        new_btn.connect("clicked", lambda *_: self._new_note())
        header.pack_start(self.list_toggle)
        header.pack_start(new_btn)
        self.search_btn = header_toggle("Search", self._focus_search, "flat")
        header.pack_end(header_toggle("Settings", self._show_settings, "settings"))
        self.actions_toggle = header_toggle("Actions", self._toggle_actions, "drawer")
        header.pack_end(self.actions_toggle)
        header.pack_end(header_toggle("Focus", self._toggle_focus_mode, "focus"))
        header.pack_end(self.search_btn)
        header.set_show_title_buttons(True)
        return header

    def _status_bar(self):
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12,
                      css_classes=["statusbar"])
        self.counts_label = Gtk.Label(label="0 words · 0 chars", xalign=0.0,
                                      hexpand=True)
        self.sync_label = Gtk.Label(label="sync off")
        self.syntax_label = Gtk.Label(label="markdown")
        bar.append(self.counts_label)
        bar.append(self.sync_label)
        bar.append(self.syntax_label)
        return bar

    # -- config -----------------------------------------------------------

    def _load_cfg(self) -> dict:
        from .paths import load_config

        return load_config()

    def apply_ui_config(self):
        ui = self.cfg.get("ui") or {}
        self.new_note_timeout = launch.timeout_from_config(
            ui.get("new_note_after_seconds"))
        self.editor.apply_font(ui.get("font_family"), ui.get("font_size"),
                               ui.get("line_height"))
        width = int(ui.get("column_width", 740))
        self._column.get_first_child().set_size_request(min(width, 1200), -1)
        for revealer, key in ((self.left_revealer, "left_drawer"),
                              (self.right_revealer, "right_drawer")):
            visible = bool(ui.get(key, False))
            revealer.set_reveal_child(visible)
        self._sync_toggle_states()

    def _persist_ui(self):
        from .paths import save_config

        self.cfg = save_config({"ui": {
            "left_drawer": self.left_revealer.get_reveal_child(),
            "right_drawer": self.right_revealer.get_reveal_child(),
            "new_note_after_seconds": self.new_note_timeout,
        }})

    # -- toggles ----------------------------------------------------------

    def _toggle_list(self):
        self.left_revealer.set_reveal_child(
            not self.left_revealer.get_reveal_child())
        self._persist_ui()
        self._sync_toggle_states()

    def _toggle_actions(self):
        self.right_revealer.set_reveal_child(
            not self.right_revealer.get_reveal_child())
        self._persist_ui()
        self._sync_toggle_states()

    def _toggle_focus_mode(self):
        entering = self.header.get_visible()  # chrome shown = entering focus
        self.header.set_visible(not entering)
        self.statusbar.set_visible(not entering)
        if entering:
            self.left_revealer.set_reveal_child(False)
            self.right_revealer.set_reveal_child(False)
        else:
            ui = self.cfg.get("ui") or {}
            self.left_revealer.set_reveal_child(bool(ui.get("left_drawer", False)))
            self.right_revealer.set_reveal_child(bool(ui.get("right_drawer", False)))
        self.editor.view.grab_focus()

    def _focus_search(self):
        if not self.left_revealer.get_reveal_child():
            self._toggle_list()
        self.list.search.grab_focus()

    def _sync_toggle_states(self):
        self.list_toggle.set_active(self.left_revealer.get_reveal_child())
        self.actions_toggle.set_active(self.right_revealer.get_reveal_child())

    # -- notes ------------------------------------------------------------

    def _new_note(self):
        self.store.purge_empty_notes_async()
        note_id = self.store.create_note_async()
        GLib.idle_add(self.list.reload, self.list.search.get_text())
        self.open_note(note_id)
        GLib.idle_add(self.editor.view.grab_focus)

    def _on_editor_save(self):
        pass  # persistence already committed; the scheduler debounce is the hook

    def _on_counts(self, text: str):
        words = len(text.split())
        chars = len(text)
        self.counts_label.set_label(f"{words} words · {chars} chars")

    def _refresh_counts(self) -> bool:
        self._on_counts(self.editor._text())
        return False

    def _sync_note(self, message: str):
        self.note(message)

    def _sync_state(self, state: str):
        label = {
            "syncing": "syncing…", "synced": "synced",
            "cannot reach sync service": "sync: service unreachable",
        }.get(state, state)
        self.sync_label.set_label(label)

    def note(self, message: str) -> None:
        self.sync_label.set_label(message)

    def select_note_id(self, note_id: str):
        self.list.select(note_id)

    # -- actions ----------------------------------------------------------

    def _run_action_by_id(self, action_id: str):
        if not self.editor.note_id:
            return
        result = ActionRunner(self.store).run(action_id, self.editor.note_id)
        self.list.reload(self.list.search.get_text())
        self.open_note(self.editor.note_id)
        return result

    def _show_settings(self):
        from .settings import SettingsDialog

        dlg = SettingsDialog(self, self.cfg, self._settings_saved)
        dlg.present()

    def _settings_saved(self, cfg: dict):
        self.cfg = cfg
        self.apply_ui_config()
        sync = sync_config()
        if sync and self.sync is None:
            from gi.repository import GLib

            self.sync = SyncScheduler(self.store, sync,
                                      on_state=self._sync_state, glib=GLib,
                                      export_bundle=_export_off_main)
            self.editor.on_save = self.sync.note_saved
        elif not sync and self.sync is not None:
            self.sync.stop()  # cleared in Settings: cancel timers cleanly
            self.sync = None
        elif sync and self.sync is not None:
            self.sync.stop()  # endpoint changed: reconfigure cleanly
            from gi.repository import GLib

            self.sync = SyncScheduler(self.store, sync,
                                      on_state=self._sync_state, glib=GLib,
                                      export_bundle=_export_off_main)
            self.editor.on_save = self.sync.note_saved

    def _show_history(self):
        if not self.editor.note_id:
            return

        def restored(note_id):
            self.open_note(note_id)

        dlg = HistoryDialog(self, self.store, self.editor.note_id, restored)
        dlg.present()

    def _show_switcher(self):
        from .switcher import SwitcherDialog

        def picked(kind, value):
            if kind == "note":
                self.open_note(value)
            elif kind == "tag":
                self.list.tag_filter.set_text(value)
                self.list.reload(self.list.search.get_text())
            elif kind == "workspace":
                ws = self.store.workspace(value)
                if ws:
                    self.apply_workspace(ws["spec"])
            elif kind == "action":
                self._run_action_by_id(value)

        dlg = SwitcherDialog(self, self.store, picked)
        dlg.present()

    def apply_workspace(self, spec: dict):
        self.list.reload_spec(spec)

    def save_workspace(self):
        name = time.strftime("workspace %m-%d %H:%M")
        spec = {"folders": [INBOX], "tags": [], "tag_match": "any",
                "order": "modified DESC"}
        self.store.save_workspace(name, spec)
        self.reload_workspaces()

    def reload_actions(self):
        self.action_list.reload(self.store.actions())

    def reload_workspaces(self):
        pass  # workspaces come through the switcher and specs

    # -- keys -------------------------------------------------------------

    def _focus_kind(self) -> str:
        focus = self.get_focus()
        if isinstance(focus, Gtk.TextView) or isinstance(focus, Gtk.Editable):
            return keys.FOCUS_TEXT
        if isinstance(focus, (Gtk.ListBoxRow, Gtk.ListBox)):
            return keys.FOCUS_LIST
        return keys.FOCUS_OTHER

    def _on_key(self, _controller, keyval, _keycode, state):
        name = Gdk.keyval_name(keyval)
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        action = keys.resolve(ctrl, shift, name, self._focus_kind())
        return self._dispatch(action)

    def _dispatch(self, action: str | None) -> bool:
        if action is None:
            return False
        handler = {
            "new-note": self._new_note,
            "toggle-list": self._toggle_list,
            "toggle-actions": self._toggle_actions,
            "switcher": self._show_switcher,
            "toggle-preview": self._toggle_preview,
            "history": self._show_history,
            "settings": self._show_settings,
            "save-workspace": self.save_workspace,
            "close-window": self.close,
            "refresh-list": lambda: self.list.reload(self.list.search.get_text()),
            "run-action": self._run_selected_action,
            "focus-mode": self._toggle_focus_mode,
            "cursor-down": lambda: self.list.move_cursor(1),
            "cursor-up": lambda: self.list.move_cursor(-1),
            "open": lambda: self.open_note(self.list.current_note_id() or ""),
            "clear-selection": lambda: self.list.listbox.select_row(None),
            "flag": self._flag_selected,
            "archive": self._archive_selected,
            "trash": self._trash_selected,
        }.get(action)
        if handler is None:
            return False
        handler()
        return True

    def _run_selected_action(self):
        action_id = self.action_list.selected_id()
        if action_id:
            self._run_action_by_id(action_id)

    def _flag_selected(self):
        note_id = self.list.current_note_id()
        if note_id:
            note = self.store.get_note(note_id)
            if note:
                self.store.set_flag_async(note_id, not note["flagged"])

    def _archive_selected(self):
        note_id = self.list.current_note_id()
        if note_id:
            self.store.set_folder_async(note_id, ARCHIVE)
            GLib.idle_add(self.list.reload)

    def _trash_selected(self):
        note_id = self.list.current_note_id()
        if note_id:
            self.store.set_folder_async(note_id, TRASH)
            GLib.idle_add(self.list.reload)

    def _toggle_preview(self):
        visible = not self.preview.get_visible()
        self.preview.set_visible(visible)
        if visible:
            self.preview.show_markdown(self.editor._text())


def header_toggle(label, callback, kind):
    btn = Gtk.Button(label=label)
    btn.connect("clicked", lambda *_: callback())
    btn.add_css_class("flat")
    return btn


class ActionDrawer:
    """The right drawer's content: the actions, one click to run on the open
    note."""

    def __init__(self, store, run_cb):
        self.store = store
        self.run_cb = run_cb
        self.listbox = Gtk.ListBox()
        self.listbox.connect("row-activated", self._on_row)
        self.reload([])

    def reload(self, actions):
        child = self.listbox.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.listbox.remove(child)
            child = nxt
        self._ids = []
        for action in actions:
            row = Gtk.ListBoxRow()
            row.action_id = action["id"]
            row.set_child(Gtk.Label(label=action["name"], xalign=0.0,
                                    margin_top=4, margin_bottom=4,
                                    margin_start=8, margin_end=8))
            self.listbox.append(row)
            self._ids.append(action["id"])

    def _on_row(self, _box, row):
        self.run_cb(row.action_id)

    def selected_id(self):
        row = self.listbox.get_selected_row()
        return row.action_id if row else None


class NoteList(Gtk.Box):
    def __init__(self, store: Store, on_open):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.store = store
        self.on_open = on_open
        self.search = Gtk.SearchEntry()
        self.search.connect("search-changed", self._on_search)
        self.tag_filter = Gtk.Entry(placeholder_text="filter tags (comma = all of)",
                                    hexpand=True)
        self.tag_filter.connect("changed", self._on_search)
        filter_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        filter_row.append(self.search)
        filter_row.append(self.tag_filter)
        self.listbox = Gtk.ListBox()
        self.listbox.set_vexpand(True)
        self.listbox.connect("row-activated", self._on_row_activated)
        self.append(filter_row)
        self.append(Gtk.ScrolledWindow(child=self.listbox))
        self.search.connect("activate", lambda *_: self.focus_first())
        list_key = Gtk.EventControllerKey()
        list_key.connect("key-pressed", self._on_list_key)
        self.listbox.add_controller(list_key)
        self.reload()

    def _on_row_activated(self, _box, row):
        if row:
            self.on_open(row.note_id)

    def _on_list_key(self, _controller, keyval, _keycode, state):
        name = Gdk.keyval_name(keyval)
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        action = keys.resolve(ctrl, False, name, keys.FOCUS_LIST)
        if action and not ctrl:
            window = self.get_root()
            if window is not None and hasattr(window, "_dispatch"):
                return window._dispatch(action)
        return False

    def select(self, note_id: str):
        row = self.listbox.get_first_child()
        while row:
            if getattr(row, "note_id", None) == note_id:
                self.listbox.select_row(row)
                return
            row = row.get_next_sibling()

    def reload(self, query: str = ""):
        child = self.listbox.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.listbox.remove(child)
            child = nxt
        spec = self._current_spec()
        rows = (self.store.search(query) if query
                else self.store.list_notes(folder=None, **{
                    k: v for k, v in spec.items() if k != "order"}))
        for note in rows[:200]:
            row = Gtk.ListBoxRow()
            title = (note["content"] or "").strip().splitlines()
            label = Gtk.Label(label=(title[0][:60] if title else "(empty note)"),
                              halign=Gtk.Align.START, margin_top=4, margin_bottom=4,
                              margin_start=8, margin_end=8)
            row.set_child(label)
            row.note_id = note["id"]
            self.listbox.append(row)
        self._rows = rows

    def reload_spec(self, spec: dict):
        self.tag_filter.set_text(",".join(spec.get("tags") or []))
        self.reload(self.search.get_text())

    def _on_search(self, *_):
        self.reload(self.search.get_text())

    def focus_first(self):
        row = self.listbox.get_first_child()
        if row:
            self.listbox.select_row(row)
            self.on_open(row.note_id)

    def current_note_id(self) -> str | None:
        row = self.listbox.get_selected_row()
        return row.note_id if row else None

    def move_cursor(self, step: int) -> None:
        row = self.listbox.get_selected_row()
        target = row
        if row is None:
            target = self.listbox.get_first_child()
        elif step < 0:
            target = row.get_prev_sibling() or row
        else:
            target = row.get_next_sibling() or row
        if target:
            self.listbox.select_row(target)
            self.on_open(target.note_id)

    def _current_spec(self) -> dict:
        tags = [t.strip() for t in self.tag_filter.get_text().split(",") if t.strip()]
        return {"folders": None, "tags": tags or None,
                "tag_match": "all" if len(tags) > 1 else "any",
                "order": "modified DESC"}


def run_main(service: bool = False) -> int:
    """The app. With ``service=True`` the process registers as a GApplication
    service, holds itself resident, and hides its window on close instead of
    exiting — later activations present the same window in one round-trip."""
    import sys

    from gi.repository import Adw, Gio

    from . import APP_ID
    from .bundles import init_starter_pack
    from .capture import CaptureWindow

    store = Store(db_path())
    init_starter_pack(store)  # idempotent by name; edits are kept
    store.attach_writer()  # the fsync path moves off the GTK thread
    app = Adw.Application(application_id=APP_ID,
                          flags=Gio.ApplicationFlags.HANDLES_OPEN)
    win = None
    capture = None

    def on_capture(_action, _param):
        nonlocal capture
        if capture is None:
            capture = CaptureWindow(app, store)
            capture.connect("destroy", lambda *_: _clear_capture())
        capture.present()

    def _clear_capture():
        nonlocal capture
        capture = None

    action = Gio.SimpleAction.new("capture", None)
    action.connect("activate", on_capture)
    app.add_action(action)

    open_uri = Gio.SimpleAction.new("open-uri", GLib.VariantType("s"))
    open_uri.connect("activate", on_open_uri)
    app.add_action(open_uri)

    if service:
        # A service launch emits `startup`, not `activate`: hold here or the
        # daemon exits on the inactivity timeout with no window ever created.
        app.connect("startup", lambda a: a.hold())

    def show(_app):
        nonlocal win
        if win is None:
            win = MainWindow(_app, store, resident=service)
        win.present()  # raise first; the note/list work follows on idle
        GLib.idle_add(win.reactivate)
        GLib.idle_add(win.editor.view.grab_focus)

    def on_open_uri(_action, param):
        uri = param.get_string()
        if uri.startswith("omacatch://"):
            _handle_url(store, uri)
        show(app)

    def on_open(_app, files, _n, _hint):
        for f in files:
            url = f.get_uri()
            if url.startswith("omacatch://"):
                _handle_url(store, url)
        show(_app)

    app.connect("open", on_open)
    app.connect("activate", show)
    argv = [sys.argv[0]] + (["--gapplication-service"] if service else [])
    try:
        return app.run(argv)
    finally:
        store.close()  # drains the writer before the checkpoint


def _export_off_main() -> dict:
    """Bundle export on a throwaway connection: runs inside the sync worker so
    the main thread never pays the full-table scan per flight."""
    s = Store(db_path())
    try:
        return s.export_bundle()
    finally:
        s.close(checkpoint=False)


def _handle_url(store, url: str) -> str:
    from . import urlhandler

    parsed = urlhandler.parse(url)
    return urlhandler.apply(store, parsed)

