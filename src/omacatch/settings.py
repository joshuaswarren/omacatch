"""The settings dialog: New-Note-After timeout, editor typography, column
width, drawers, and the live-sync endpoint. Saves through paths.save_config
and calls back so the window applies immediately."""

from __future__ import annotations

import os

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gtk

from . import launch
from .paths import save_config

TIMEOUT_LABELS = [label for label, _ in launch.TIMEOUT_CHOICES]


class SettingsDialog(Gtk.Dialog):
    def __init__(self, parent, cfg: dict, on_saved):
        super().__init__(title="Settings", transient_for=parent, modal=True)
        self.set_default_size(520, 420)
        self.add_button("Close", Gtk.ResponseType.CLOSE)
        self.on_saved = on_saved
        ui = cfg.get("ui") or {}
        sync = cfg.get("sync") or {}

        grid = Gtk.Grid(column_spacing=12, row_spacing=10,
                        margin_top=12, margin_bottom=12,
                        margin_start=12, margin_end=12)

        def label(text):
            return Gtk.Label(label=text, xalign=0.0, css_classes=["dialog-label"])

        # New Note After
        self.timeout_combo = Gtk.DropDown(
            model=Gtk.StringList(strings=TIMEOUT_LABELS))
        current = ui.get("new_note_after_seconds", launch.DEFAULT_TIMEOUT)
        labels = {value: i for i, (_label, value) in enumerate(launch.TIMEOUT_CHOICES)}
        self.timeout_combo.set_selected(labels.get(current, labels[launch.DEFAULT_TIMEOUT]))
        grid.attach(label("New note after"), 0, 0, 1, 1)
        grid.attach(self.timeout_combo, 1, 0, 1, 1)

        # Editor typography
        self.font_entry = Gtk.Entry(text=str(ui.get("font_family", "monospace")))
        self.size_spin = Gtk.SpinButton.new_with_range(8, 32, 1)
        self.size_spin.set_value(int(ui.get("font_size", 11)))
        self.height_spin = Gtk.SpinButton.new_with_range(1.0, 2.0, 0.05)
        self.height_spin.set_value(float(ui.get("line_height", 1.4)))
        self.width_spin = Gtk.SpinButton.new_with_range(480, 1600, 20)
        self.width_spin.set_value(int(ui.get("column_width", 740)))
        grid.attach(label("Font family"), 0, 1, 1, 1)
        grid.attach(self.font_entry, 1, 1, 1, 1)
        grid.attach(label("Font size"), 0, 2, 1, 1)
        grid.attach(self.size_spin, 1, 2, 1, 1)
        grid.attach(label("Line height"), 0, 3, 1, 1)
        grid.attach(self.height_spin, 1, 3, 1, 1)
        grid.attach(label("Column width"), 0, 4, 1, 1)
        grid.attach(self.width_spin, 1, 4, 1, 1)

        # Sync
        self.url_entry = Gtk.Entry(text=str(sync.get("url", "")), hexpand=True)
        self.token_entry = Gtk.Entry(text=str(sync.get("token_file", "")), hexpand=True)
        grid.attach(label("Sync URL"), 0, 5, 1, 1)
        grid.attach(self.url_entry, 1, 5, 1, 1)
        grid.attach(label("Sync token file"), 0, 6, 1, 1)
        grid.attach(self.token_entry, 1, 6, 1, 1)

        save = Gtk.Button(label="Save", css_classes=["suggested-action"])
        save.connect("clicked", self._save)
        grid.attach(save, 1, 7, 1, 1)

        scroll = Gtk.ScrolledWindow(child=grid)
        self.get_content_area().append(scroll)

    def _save(self, _btn):
        timeout = launch.TIMEOUT_CHOICES[self.timeout_combo.get_selected()][1]
        update = {
            "ui": {
                # None ("Never") persists as -1 so timeout_from_config can
                # tell explicit Never from an absent key (default 60s).
                "new_note_after_seconds": -1 if timeout is None else timeout,
                "font_family": self.font_entry.get_text().strip() or "monospace",
                "font_size": int(self.size_spin.get_value()),
                "line_height": round(self.height_spin.get_value(), 2),
                "column_width": int(self.width_spin.get_value()),
            },
            "sync": {
                "url": self.url_entry.get_text().strip(),
                "token_file": os.path.expanduser(self.token_entry.get_text().strip()),
            },
        }
        cfg = save_config(update)
        if self.on_saved:
            self.on_saved(cfg)
        self.close()
