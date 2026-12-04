"""The main window: note list + editor, fully keyboard-driven."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gdk, Gtk

from . import theme
from .editor import Editor
from .paths import db_path
from .store import Store

DEFAULT_W, DEFAULT_H = 875, 600
MIN_W, MIN_H = 360, 400


class NoteList(Gtk.Box):
    def __init__(self, store: Store, on_open):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.store = store
        self.on_open = on_open
        self.search = Gtk.SearchEntry()
        self.search.connect("search-changed", self._on_search)
        self.listbox = Gtk.ListBox()
        self.listbox.set_vexpand(True)
        self.append(self.search)
        self.append(Gtk.ScrolledWindow(child=self.listbox))
        self.search.connect("activate", lambda *_: self.focus_first())
        self.reload()

    def reload(self, query: str = ""):
        child = self.listbox.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.listbox.remove(child)
            child = nxt
        rows = self.store.search(query) if query else self.store.list_notes()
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

    def _on_search(self, entry):
        self.reload(entry.get_text())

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


class MainWindow(Gtk.ApplicationWindow):
    def __init__(self, app, store: Store):
        super().__init__(application=app, title="Omacatch")
        self.set_default_size(DEFAULT_W, DEFAULT_H)
        self.set_size_request(MIN_W, MIN_H)
        self.store = store
        self.editor = Editor(store)

        self.list = NoteList(store, self.open_note)
        pane = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        pane.set_start_child(self.list)
        pane.set_end_child(self.editor)
        pane.set_position(320)
        pane.set_hexpand(True)
        pane.set_vexpand(True)
        self.set_child(pane)

        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_key)
        self.add_controller(key)

        css = Gtk.CssProvider()
        css.load_from_data(theme.theme_css().encode())
        Gtk.StyleContext.add_provider_for_display(
            self.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        theme.ThemeWatcher(css, lambda: None)

    def open_note(self, note_id: str) -> None:
        self.editor.open(note_id)

    def _on_key(self, _, keyval, __, state, ___):
        name = Gdk.keyval_name(keyval)
        ctrl = state & Gdk.ModifierType.CONTROL_MASK
        if ctrl and name == "n":
            note_id = self.store.create_note()
            self.list.reload()
            self.open_note(note_id)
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
                self.store.set_folder(note_id, 1)  # archive
                self.list.reload()
            return True
        if name == "Delete":
            note_id = self.list.current_note_id()
            if note_id:
                self.store.set_folder(note_id, 2)  # trash
                self.list.reload()
            return True
        return False


def run_main() -> int:
    from gi.repository import Adw

    from . import APP_ID

    store = Store(db_path())
    app = Adw.Application(application_id=APP_ID)
    app.connect("activate", lambda a: MainWindow(a, store).present())
    try:
        return app.run()
    finally:
        store.close()
