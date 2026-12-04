"""Quick-switcher: Ctrl+K fuzzy-jumps across notes, tags, workspaces, actions."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gtk

from .fuzzy import rank


class SwitcherDialog(Gtk.Dialog):
    """Modal overlay; Enter activates the top hit, click any row."""

    def __init__(self, parent, store, on_pick):
        super().__init__(title="Quick switcher", transient_for=parent, modal=True)
        self.set_default_size(560, 400)
        self.store = store
        self.on_pick = on_pick

        box = self.get_content_area()
        self.entry = Gtk.SearchEntry(margin_top=8, margin_bottom=4,
                                     margin_start=8, margin_end=8)
        self.listbox = Gtk.ListBox()
        scroll = Gtk.ScrolledWindow(child=self.listbox)
        scroll.set_vexpand(True)
        box.append(self.entry)
        box.append(scroll)

        self.entry.connect("search-changed", self._refresh)
        self.entry.connect("activate", self._activate_top)
        self.listbox.connect("row-activated", self._on_row)
        self._rows = []
        self._refresh()

    def _refresh(self, *_):
        child = self.listbox.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.listbox.remove(child)
            child = nxt
        query = self.entry.get_text().strip()
        items = collect_items(self.store)
        matches = rank(query, items)[:20] if query else items[:20]
        self._rows = []
        for key, label, _s in matches:
            row = Gtk.ListBoxRow()
            row.key = key
            row.set_child(Gtk.Label(label=label, xalign=0.0, margin_top=3,
                                    margin_bottom=3, margin_start=8))
            self.listbox.append(row)
            self._rows.append(row)
        if self._rows:
            self.listbox.select_row(self._rows[0])

    def _pick(self, key: str):
        kind, _, value = key.partition(":")
        self.on_pick(kind, value)
        self.close()

    def _on_row(self, _box, row):
        self._pick(row.key)

    def _activate_top(self, *_):
        if self._rows:
            self._pick(self._rows[0].key)


def collect_items(store) -> list[tuple[str, str]]:
    """Headless item collection (used by the GUI and tests alike)."""
    items: list[tuple[str, str]] = []
    for note in store.list_notes(folder=None):
        first = (note["content"] or "").strip().splitlines()
        label = first[0][:60] if first else "(empty)"
        items.append((f"note:{note['id']}", f"(note) {label}"))
    for tag in store.all_tags():
        items.append((f"tag:{tag['name']}", f"(tag) {tag['name']}"))
    for ws in store.workspaces():
        items.append((f"workspace:{ws['name']}", f"(workspace) {ws['name']}"))
    for action in store.actions():
        items.append((f"action:{action['id']}", f"(action) {action['name']}"))
    return items
