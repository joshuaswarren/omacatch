"""The main window: list + editor, tags, workspaces, history, preview, actions.

Keyboard contract: j/k navigate, Enter open, Esc clear selection, / focus
search, Ctrl+N new, Ctrl+P preview toggle, Ctrl+H history, Ctrl+S save the
current filter as a workspace, Ctrl+1..9 apply the Nth workspace,
Ctrl+Enter run the selected action on the open note, f flag, e archive,
Delete trash.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gdk, Gtk

from .editor import Editor
from .history import HistoryDialog
from .paths import db_path
from .preview import PreviewPane
from .store import ARCHIVE, INBOX, Store, TRASH
from .actions import ActionRunner

DEFAULT_W, DEFAULT_H = 875, 600
MIN_W, MIN_H = 360, 400


class TagBar(Gtk.Box):
    """Tag chips for the open note + an add-tag entry with completion."""

    def __init__(self, store: Store, note_id_provider):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=6,
                         margin_top=6, margin_bottom=6, margin_start=8,
                         margin_end=8)
        self.store = store
        self.note_id_provider = note_id_provider
        self.chips = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        entry = Gtk.Entry(placeholder_text="add tag…", hexpand=True)
        completion = Gtk.EntryCompletion()
        model = Gtk.ListStore(str)
        completion.set_model(model)
        completion.set_text_column(0)
        entry.set_completion(completion)
        entry.connect("activate", self._add_tag)
        self._completion_model = model
        self._entry = entry
        self.append(self.chips)
        self.append(entry)
        self.refresh_tags_model()

    def refresh_tags_model(self):
        self._completion_model.clear()
        for tag in self.store.all_tags():
            self._completion_model.append([tag["name"]])

    def set_note(self, note_id: str | None):
        self.note_id = note_id
        self.redraw()

    def redraw(self):
        child = self.chips.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.chips.remove(child)
            child = nxt
        if not self.note_id:
            return
        for name in self.store.note_tags(self.note_id):
            chip = Gtk.Button(label=name)
            chip.add_css_class("flat")
            chip.connect("clicked", self._remove_tag, name)
            self.chips.append(chip)

    def _add_tag(self, entry):
        name = entry.get_text().strip()
        if name and self.note_id:
            self.store.add_tag(self.note_id, name)
            entry.set_text("")
            self.redraw()
            self.refresh_tags_model()

    def _remove_tag(self, _btn, name):
        if self.note_id:
            self.store.remove_tag(self.note_id, name)
            self.redraw()


class SyncScheduler:
    """Live tailnet sync: push debounced 2 s after a local save, pull every
    5 s. Network runs on a worker thread; the store merge is dispatched back
    to the GTK main loop (SQLite connections are main-thread only here).
    Offline: the failure is noted and retried on the next cycle; the local
    store and the per-keystroke persistence guarantee are unaffected."""

    PUSH_DEBOUNCE_MS = 2000
    PULL_INTERVAL_MS = 5000

    def __init__(self, store, cfg, window):
        self.store = store
        self.cfg = cfg
        self.window = window
        self._push_source = None
        self._worker = None
        from gi.repository import GLib

        self._glib = GLib
        GLib.timeout_add(self.PULL_INTERVAL_MS, self._pull_tick)

    def note_saved(self) -> None:
        if self._push_source is not None:
            self._glib.source_remove(self._push_source)
        self._push_source = self._glib.timeout_add(self.PUSH_DEBOUNCE_MS,
                                                   self._do_push)

    def _pull_tick(self) -> bool:
        self._start("pull")
        return True  # keep the interval

    def _do_push(self) -> bool:
        self._push_source = None
        self._start("push")
        return False

    def _start(self, what: str) -> None:
        import threading

        if self._worker is not None and self._worker.is_alive():
            return  # one flight at a time; the next tick catches up
        from gi.repository import GLib

        from . import sync_client

        # Store lives on the main thread (sqlite check_same_thread): export
        # HERE, run ONLY pure HTTP on the worker, merge back on the main loop.
        local_bundle = self.store.export_bundle()

        def work():
            try:
                if what == "push":
                    bundle = sync_client.post_bundle(self.cfg, local_bundle)
                else:
                    bundle = sync_client.get_bundle(self.cfg)
                GLib.idle_add(self._apply, None, bundle, what)
            except Exception as e:  # unreachable service is normal, never fatal
                GLib.idle_add(self._apply, e, None, what)

        self._worker = threading.Thread(target=work, daemon=True)
        self._worker.start()

    def _apply(self, error, bundle, what: str) -> bool:
        self._worker = None
        from . import sync as syncmod

        if error is not None:
            self.window.note(f"sync: {error}")
            return False
        summary = syncmod.merge_into(self.store, bundle)
        if summary.get("created") or summary.get("updated") or summary.get("conflicted"):
            self.list.reload(self.list.search.get_text())
            if self.current_note_id:
                self.open_note(self.current_note_id)
        conflicted = summary.get("conflicted")
        if conflicted:
            self.window.note(f"sync: {conflicted} conflict copies arrived")
        return False  # one-shot idle callback


class MainWindow(Gtk.ApplicationWindow):
    def __init__(self, app, store: Store):
        super().__init__(application=app, title="Omacatch")
        self.set_default_size(DEFAULT_W, DEFAULT_H)
        self.set_size_request(MIN_W, MIN_H)
        self.store = store
        self.workspace_names: list[str] = []
        self.active_spec: dict = {}

        self.editor = Editor(store)
        self.preview = PreviewPane()
        self.preview.set_visible(False)
        self.editor.preview = self.preview

        self.tagbar = TagBar(store, lambda: self.editor.note_id)
        editor_side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        editor_side.append(self.editor)
        editor_side.append(self.preview)
        editor_side.append(self.tagbar)

        # action bar: pick an action, run it on the open note
        self.action_model = Gtk.ListStore(str, str)  # name, id
        self.action_combo = Gtk.ComboBox(model=self.action_model)
        self.action_combo.set_entry_text_column(0)
        run_btn = Gtk.Button(label="Run")
        run_btn.connect("clicked", self._run_action)
        self.action_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6,
                                  margin_start=8, margin_end=8, margin_bottom=6)
        self.action_bar.append(Gtk.Label(label="Action:"))
        self.action_bar.append(self.action_combo)
        self.action_bar.append(run_btn)

        editor_side.append(self.action_bar)

        self.list = NoteList(store, self.open_note)
        pane = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        pane.set_start_child(self.list)
        pane.set_end_child(editor_side)
        pane.set_position(320)
        pane.set_hexpand(True)
        pane.set_vexpand(True)
        self.set_child(pane)

        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_key)
        self.add_controller(key)

        from . import theme

        css = Gtk.CssProvider()
        css.load_from_data(theme.theme_css().encode())
        Gtk.StyleContext.add_provider_for_display(
            self.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        theme.ThemeWatcher(css, lambda: None)
        self.reload_actions()
        self.reload_workspaces()
        self.sync = None
        self._notes = []
        from .paths import sync_config

        cfg = sync_config()
        if cfg:
            self.sync = SyncScheduler(store, cfg, self)
            self.editor.on_save = self.sync.note_saved

    def note(self, message: str) -> None:
        """A status line for transient sync/other notices (statusbar later)."""
        self._notes.append(message)
        del self._notes[:-20]

    # -- data refresh ----------------------------------------------------

    def reload_actions(self):
        self.action_model.clear()
        for action in self.store.actions():
            self.action_model.append([action["name"], action["id"]])

    def reload_workspaces(self):
        self.workspace_names = [w["name"] for w in self.store.workspaces()]

    def open_note(self, note_id: str) -> None:
        self.editor.open(note_id)
        self.tagbar.set_note(note_id)

    def apply_workspace(self, spec: dict) -> None:
        self.active_spec = spec
        self.list.reload_spec(spec)

    def save_workspace(self) -> None:
        import time

        name = time.strftime("workspace %m-%d %H:%M")
        spec = {"folders": [INBOX], "tags": [], "tag_match": "any",
                "order": "modified DESC"}
        self.store.save_workspace(name, spec)
        self.reload_workspaces()

    # -- actions ---------------------------------------------------------

    def _run_action(self, _btn=None):
        sel = self.action_combo.get_active_iter()
        if sel is None or not self.editor.note_id:
            return
        action_id = self.action_model[sel][1]
        result = ActionRunner(self.store).run(action_id, self.editor.note_id)
        self.list.reload(self.list.search.get_text())
        self.open_note(self.editor.note_id)
        return result

    def _toggle_preview(self):
        visible = not self.preview.get_visible()
        self.preview.set_visible(visible)
        if visible:
            self.preview.show_markdown(self.editor._text())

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
                it = self.action_model.get_iter_first()
                idx = 0
                while it is not None:
                    if self.action_model[it][1] == value:
                        self.action_combo.set_active(idx)
                        break
                    it = self.action_model.iter_next(it)
                    idx += 1
                self._run_action()

        dlg = SwitcherDialog(self, self.store, picked)
        dlg.present()

    # -- actions ---------------------------------------------------------

    def _on_key(self, _, keyval, __, state, ___):
        name = Gdk.keyval_name(keyval)
        ctrl = state & Gdk.ModifierType.CONTROL_MASK
        if ctrl and name == "n":
            note_id = self.store.create_note()
            self.list.reload()
            self.open_note(note_id)
            return True
        if ctrl and name == "p":
            self._toggle_preview()
            return True
        if ctrl and name == "h":
            self._show_history()
            return True
        if ctrl and name == "k":
            self._show_switcher()
            return True
        if ctrl and name == "s":
            self.save_workspace()
            return True
        if ctrl and name in [str(i) for i in range(1, 10)]:
            idx = int(name) - 1
            if idx < len(self.workspace_names):
                ws = self.store.workspace(self.workspace_names[idx])
                if ws:
                    self.apply_workspace(ws["spec"])
            return True
        if ctrl and name == "Return":
            self._run_action()
            return True
        if ctrl and name == "r":
            self.list.reload(self.list.search.get_text())
            return True
        if name == "j" or name == "Down":
            self.list.move_cursor(1)
            return True
        if name == "k" or name == "Up":
            self.list.move_cursor(-1)
            return True
        if name == "Return":
            note_id = self.list.current_note_id()
            if note_id:
                self.open_note(note_id)
            return True
        if name == "Escape":
            self.list.listbox.select_row(None)
            return True
        if name == "slash" and not ctrl:
            self.list.search.grab_focus()
            return True
        if name == "f":
            note_id = self.list.current_note_id()
            if note_id:
                note = self.store.get_note(note_id)
                if note:
                    self.store.set_flag(note_id, not note["flagged"])
            return True
        if name == "e":
            note_id = self.list.current_note_id()
            if note_id:
                self.store.set_folder(note_id, ARCHIVE)
                self.list.reload()
            return True
        if name == "Delete":
            note_id = self.list.current_note_id()
            if note_id:
                self.store.set_folder(note_id, TRASH)
                self.list.reload()
            return True
        return False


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
        self.append(filter_row)
        self.append(Gtk.ScrolledWindow(child=self.listbox))
        self.search.connect("activate", lambda *_: self.focus_first())
        self.reload()

    def _current_spec(self) -> dict:
        tags = [t.strip() for t in self.tag_filter.get_text().split(",") if t.strip()]
        return {"folders": None, "tags": tags or None,
                "tag_match": "all" if len(tags) > 1 else "any",
                "order": "modified DESC"}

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
            label = Gtk.Label(label=(title[0][:60] if title else "(empty)"),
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


def run_main() -> int:
    from gi.repository import Adw, Gio

    from . import APP_ID
    from .bundles import init_starter_pack

    store = Store(db_path())
    init_starter_pack(store)  # idempotent by name; edits are kept
    app = Adw.Application(application_id=APP_ID,
                          flags=Gio.ApplicationFlags.HANDLES_OPEN)
    win = None

    def on_open(_app, files, _n, _hint):
        for f in files:
            url = f.get_uri()
            if url.startswith("omacatch://"):
                _handle_url(store, url)
        nonlocal win
        if win is None:
            win = MainWindow(_app, store)
            win.present()
        win.present()

    def on_activate(_app):
        nonlocal win
        if win is None:
            win = MainWindow(_app, store)
        win.present()

    app.connect("open", on_open)
    app.connect("activate", on_activate)
    try:
        return app.run()
    finally:
        store.close()


def _handle_url(store, url: str) -> str:
    from . import urlhandler

    parsed = urlhandler.parse(url)
    return urlhandler.apply(store, parsed)
