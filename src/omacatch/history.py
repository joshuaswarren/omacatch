"""Version-history dialog: browse SQLite snapshots, restore with one click."""

from __future__ import annotations

import datetime

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gtk


class HistoryDialog(Gtk.Dialog):
    def __init__(self, parent, store, note_id: str, on_restored=None):
        super().__init__(title="Version history", transient_for=parent, modal=True)
        self.set_default_size(640, 480)
        self.add_button("Close", Gtk.ResponseType.CLOSE)
        self.store = store
        self.note_id = note_id
        self.on_restored = on_restored
        self.revisions = store.revisions(note_id)

        self.listbox = Gtk.ListBox()
        for rev in self.revisions:
            row = Gtk.ListBoxRow()
            row.seq = rev["seq"]
            when = datetime.datetime.fromtimestamp(rev["saved_at"])
            stamp = when.strftime("%m-%d %H:%M")
            first = (rev["content"] or "").strip().splitlines()
            title = first[0][:48] if first else "(empty)"
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8,
                          margin_top=4, margin_bottom=4, margin_start=8, margin_end=8)
            box.append(Gtk.Label(label=f"#{rev['seq']}  {stamp}",
                                 xalign=0.0, width_chars=14))
            box.append(Gtk.Label(label=title, xalign=0.0, hexpand=True,
                                 ellipsize=3))  # Pango.EllipsizeMode.END
            btn = Gtk.Button(label="Restore")
            btn.connect("clicked", self._restore, row)
            box.append(btn)
            row.set_child(box)
            self.listbox.append(row)

        scroll = Gtk.ScrolledWindow(child=self.listbox)
        scroll.set_vexpand(True)
        self.get_content_area().append(scroll)

    def _restore(self, _btn, row):
        self.store.restore_revision(self.note_id, row.seq)
        if self.on_restored:
            self.on_restored(self.note_id)
        self.close()
