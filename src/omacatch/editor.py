"""The editor pane: a TextView wired to the per-keystroke persistence contract."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gtk


class Editor(Gtk.Box):
    """Buffer changes commit to the Store before the signal returns."""

    def __init__(self, store):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.store = store
        self.note_id: str | None = None
        self._loading = False
        self.preview = None  # set by MainWindow when the preview pane exists
        self.on_save = None  # set by MainWindow: fired after each committed keystroke

        self.buffer = Gtk.TextBuffer()
        self.view = Gtk.TextView(buffer=self.buffer, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                 monospace=True)
        self.view.set_vexpand(True)
        self.append(self.view)
        self.buffer.connect("changed", self._on_changed)
        self.view.connect("unmap", self._on_unmap)  # focus-out/close path

    def open(self, note_id: str) -> None:
        self._loading = True
        self.note_id = note_id
        note = self.store.get_note(note_id)
        self.buffer.set_text(note["content"] if note else "")
        self._loading = False
        view = self.view
        view.grab_focus()
        end = self.buffer.get_end_iter()
        self.buffer.place_cursor(end)
        self.store.touch_accessed(note_id)

    def _on_changed(self, buffer: Gtk.TextBuffer) -> None:
        if self._loading or self.note_id is None:
            return
        # The contract: commit before the signal returns. No debounce.
        self.store.save_content(self.note_id, self._text())
        if self.on_save:
            self.on_save()
        if self.preview is not None and self.preview.get_visible():
            self.preview.show_markdown(self._text())

    def _on_unmap(self, *_):
        if self.note_id is not None:
            self.store.snapshot(self.note_id)

    def _text(self) -> str:
        start, end = self.buffer.get_bounds()
        return self.buffer.get_text(start, end, True)
