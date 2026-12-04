"""Quick capture: the floating window that is always one keystroke from a note."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gdk, Gtk

from . import theme
from .paths import db_path
from .store import Store

DEFAULT_W, DEFAULT_H = 480, 360


class CaptureWindow(Gtk.ApplicationWindow):
    """Type to capture. Esc saves-and-closes. Ctrl+Enter snapshots and closes.

    The note row is created on the first keystroke so aborting with Esc and no
    input leaves no empty rows behind. Content commits per keystroke from the
    same contract as the main editor.
    """

    def __init__(self, app, store: Store):
        super().__init__(application=app, title="Omacatch Capture")
        self.set_default_size(DEFAULT_W, DEFAULT_H)
        self.store = store
        self.note_id: str | None = None

        self.buffer = Gtk.TextBuffer()
        view = Gtk.TextView(buffer=self.buffer, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                            monospace=True)
        view.set_vexpand(True)
        self.set_child(view)

        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_key)
        self.add_controller(key)

        self.buffer.connect("changed", self._on_changed)

        css = Gtk.CssProvider()
        css.load_from_data(theme.theme_css().encode())
        Gtk.StyleContext.add_provider_for_display(
            self.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        theme.ThemeWatcher(css, lambda: None)
        view.grab_focus()

    def _on_key(self, _, keyval, __, ___, ____):
        name = Gdk.keyval_name(keyval)
        if name == "Escape":
            self._close_note()
            return True
        if name in ("Return", "KP_Enter"):
            seat = self.get_display().get_default_seat()
            state = seat.get_keyboard().get_modifier_state()
            if state & Gdk.ModifierType.CONTROL_MASK:
                self._close_note(snapshot=True)
                return True
        return False

    def _on_changed(self, _buffer: Gtk.TextBuffer) -> None:
        if self.note_id is None:
            self.note_id = self.store.create_note_async()
        self.store.save_content_async(self.note_id, self._text())

    def _close_note(self, snapshot: bool = False) -> None:
        text = self._text()
        if self.note_id is not None:
            self.store.save_content_async(self.note_id, text)
            if snapshot and text:
                self.store.snapshot_async(self.note_id)
            if self.store.writer is not None:
                self.store.writer.flush()  # the window is going away; land it first
        self.destroy()

    def _text(self) -> str:
        start, end = self.buffer.get_bounds()
        return self.buffer.get_text(start, end, True)


def run_capture_main() -> int:
    """Console-script entry: instant capture window (target: visible < 100 ms)."""
    return run_capture()


def run_capture() -> int:
    """Hot path first: when the resident service is up, its ``capture`` action
    raises the window in-process — no Python or GTK startup at all. The
    standalone window stays as the cold fallback."""
    import subprocess

    from . import APP_ID

    try:
        probe = subprocess.run(
            ["gapplication", "action", APP_ID, "capture"],
            capture_output=True, check=False, timeout=5)
        if probe.returncode == 0:
            return 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    from gi.repository import Adw

    from . import CAPTURE_APP_ID

    store = Store(db_path())
    store.attach_writer()
    app = Adw.Application(application_id=CAPTURE_APP_ID)
    app.connect("activate", lambda a: CaptureWindow(a, store).present())
    try:
        return app.run()
    finally:
        store.close()
