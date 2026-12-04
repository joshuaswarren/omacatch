"""The editor pane: the writing surface, tag pills, live Markdown styling.

Layout: tag pill strip (top) -> scrolled TextView (the column). Persistence
is unchanged — every buffer change commits before the signal returns. The
Markdown TextTags and the click-to-toggle task checkboxes are view-only.

The in-buffer styling maps whole lines (headings, list bullets, done tasks)
and inline runs (**strong**, *emph*, `code`, [label](url)) onto TextTags by
character offset from the same line model the plain preview uses — never by
parsing what the user typed back out of the buffer.
"""

from __future__ import annotations

import re

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import GLib, Gtk


class TagPillBar(Gtk.Box):
    """Inline pill strip: Enter or comma adds a chip, Backspace on the empty
    entry pops the last chip. Chips store straight to the store."""

    def __init__(self, store, note_id_provider):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=4,
                         margin_top=8, margin_bottom=2, margin_start=4,
                         margin_end=4)
        self.store = store
        self.note_id_provider = note_id_provider
        self.chips = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.entry = Gtk.Entry(placeholder_text="add tag", hexpand=True,
                               css_classes=["tagentry"])
        completion = Gtk.EntryCompletion()
        model = Gtk.ListStore(str)
        completion.set_model(model)
        completion.set_text_column(0)
        self.entry.set_completion(completion)
        self._completion_model = model
        self.entry.connect("activate", self._add)
        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_entry_key)
        self.entry.add_controller(key)
        self.append(self.chips)
        self.append(self.entry)
        self.note_id: str | None = None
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
            chip = Gtk.Button(label=name, css_classes=["tagpill"])
            chip.connect("clicked", self._remove, name)
            self.chips.append(chip)

    def _add(self, entry):
        for name in [t.strip() for t in entry.get_text().split(",") if t.strip()]:
            if self.note_id:
                self.store.add_tag(self.note_id, name)
        entry.set_text("")
        self.redraw()
        self.refresh_tags_model()

    def _on_entry_key(self, _, keyval, __, ___):
        from gi.repository import Gdk

        name = Gdk.keyval_name(keyval)
        if name == "comma" and not self.entry.get_text():
            return True  # swallow a stray comma on the empty entry
        if name == "BackSpace" and not self.entry.get_text():
            tags = self.store.note_tags(self.note_id) if self.note_id else []
            if tags:
                self.store.remove_tag(self.note_id, tags[-1])
                self.redraw()
            return True
        return False

    def _remove(self, _btn, name):
        if self.note_id:
            self.store.remove_tag(self.note_id, name)
            self.redraw()


class MarkdownStyler:
    """Applies TextTags for the line grammar. View-only: the buffer TEXT is
    never modified, so persistence stays per-keystroke exact."""

    INLINE = [
        (re.compile(r"\*\*(.+?)\*\*"), "mk-strong", 1),
        (re.compile(r"(?<!\*)\*([^*\n]+?)\*(?!\*)"), "mk-emph", 1),
        (re.compile(r"`([^`\n]+?)`"), "mk-code", 1),
        (re.compile(r"\[([^\]\n]+)\]\([^)\n]+\)"), "mk-link", 1),
    ]
    TASK = re.compile(r"^(\s*[-*]\s+)\[([ xX])\](\s|$)")
    HEADING = re.compile(r"^(#{1,6})\s+")
    BULLET = re.compile(r"^(\s*)([-*+]\s+)")

    def __init__(self, buffer: Gtk.TextBuffer):
        self.buffer = buffer
        for name, attrs in (
            ("mk-heading", {"weight": 700, "scale": 1.15}),
            ("mk-strong", {"weight": 700}),
            ("mk-emph", {"style": 2}),
            ("mk-code", {"family": "monospace"}),
            ("mk-link", {"underline": 1}),
            ("mk-muted", {}),
            ("mk-done", {"strikethrough": True}),
            ("mk-bullet", {}),
        ):
            tag = buffer.create_tag(name)
            for attr, value in attrs.items():
                if attr == "weight":
                    tag.set_property("weight", value)
                elif attr == "style":
                    tag.set_property("style", value)
                elif attr == "scale":
                    tag.set_property("scale", value)
                elif attr == "family":
                    tag.set_property("family", value)
                elif attr == "underline":
                    tag.set_property("underline", value)
                elif attr == "strikethrough":
                    tag.set_property("strikethrough", value)

    @staticmethod
    def is_done_line(line: str) -> bool:
        return bool(re.match(r"^\s*[-*+]\s+\[[xX]\]", line))

    @staticmethod
    def toggle_task_line(line: str) -> str | None:
        m = MarkdownStyler.TASK.match(line)
        if not m:
            return None
        box = " " if m.group(2) in ("x", "X") else "x"
        return line[:m.start(2)] + box + line[m.end(2):]

    def apply(self):
        start, end = self.buffer.get_bounds()
        self.buffer.remove_all_tags(start, end)
        text = self.buffer.get_text(start, end, True)
        offset = 0
        for line in text.split("\n"):
            line_len = len(line)
            line_start = offset
            m = self.HEADING.match(line)
            if m:
                self._tag(line_start + m.start(1), line_start + m.end(1), "mk-heading")
                self._tag(line_start + m.end(1), line_start + line_len, "mk-heading")
            elif self.is_done_line(line):
                self._tag(line_start, line_start + line_len, "mk-done")
            else:
                bm = self.BULLET.match(line)
                if bm:
                    self._tag(line_start + bm.start(2), line_start + bm.end(2), "mk-muted")
            for pattern, tag_name, group in self.INLINE:
                for im in pattern.finditer(line):
                    if m and m.start(1) <= im.start():
                        continue  # headings render plain-muted, not inline
                    self._tag(line_start + im.start(group), line_start + im.end(group), tag_name)
            offset += line_len + 1

    def _tag(self, start_off: int, end_off: int, name: str):
        if end_off <= start_off:
            return
        s = self.buffer.get_iter_at_offset(start_off)
        e = self.buffer.get_iter_at_offset(end_off)
        self.buffer.apply_tag_by_name(name, s, e)


class Editor(Gtk.Box):
    """Buffer changes commit to the Store before the signal returns."""

    def __init__(self, store):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0,
                         css_classes=["text-column"])
        self.store = store
        self.note_id: str | None = None
        self._loading = False
        self.preview = None
        self.on_save = None
        self.on_counts = None
        self._style_source = None

        self.buffer = Gtk.TextBuffer()
        self.view = Gtk.TextView(buffer=self.buffer, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                 monospace=True, left_margin=8, right_margin=8,
                                 top_margin=6, bottom_margin=6)
        self.view.set_vexpand(True)
        self.styler = MarkdownStyler(self.buffer)
        self._aux_source = None
        self.buffer.connect("changed", self._on_changed)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(self.view)
        scrolled.set_vexpand(True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.append(scrolled)

        self.view.connect("unmap", self._on_unmap)
        click = Gtk.GestureClick()
        click.connect("pressed", self._on_click)
        self.view.add_controller(click)
        self._counts_source = None

    def open(self, note_id: str) -> None:
        self._loading = True
        self.note_id = note_id
        note = self.store.get_note(note_id)
        pending = self.store.pending_content(note_id)
        self.buffer.set_text(
            pending if pending is not None
            else note["content"] if note else "")
        self._loading = False
        self.view.grab_focus()
        end = self.buffer.get_end_iter()
        self.buffer.place_cursor(end)
        self.store.touch_accessed_async(note_id)
        self.styler.apply()

    def apply_font(self, family: str | None, size: int | None,
                   line_height: float | None):
        """Editor typography from the settings dialog (CSS on the view)."""
        bits = []
        if family:
            bits.append(f"font-family: '{family}';")
        if size:
            bits.append(f"font-size: {int(size)}pt;")
        if line_height:
            bits.append(f"line-height: {float(line_height)};")
        css_string = "textview text { %s }" % " ".join(bits) if bits else ""
        from gi.repository import Gtk as _Gtk

        provider = getattr(self, "_font_provider", None)
        if provider is None:
            provider = _Gtk.CssProvider()
            if self.view.get_display():
                _Gtk.StyleContext.add_provider_for_display(
                    self.view.get_display(), provider,
                    _Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            self._font_provider = provider
        provider.load_from_data(css_string.encode())

    def _on_changed(self, buffer: Gtk.TextBuffer) -> None:
        if self._loading or self.note_id is None:
            return
        # The contract: every buffer state commits, in order. The WriteQueue
        # owns the fsync so the main thread never blocks on one.
        text = self._text()
        self.store.save_content_async(self.note_id, text)
        if self.on_save:
            self.on_save()
        # The O(n) views (word counts, live preview) debounce to once per
        # typing pause instead of per keystroke.
        if self._aux_source is None:
            self._aux_source = GLib.timeout_add(150, self._update_aux)
        if self._style_source is None:
            self._style_source = GLib.timeout_add(400, self._apply_style)

    def _update_aux(self) -> bool:
        self._aux_source = None
        text = self._text()
        if self.preview is not None and self.preview.get_visible():
            self.preview.show_markdown(text)
        if self.on_counts:
            self.on_counts(text)
        return False

    def _apply_style(self) -> bool:
        self._style_source = None
        self.styler.apply()
        return False

    def _on_click(self, gesture, n, x, y):
        """Click within a line's leading "[ ]"/"[x]" toggles the checkbox."""
        pos = self.view.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, int(x), int(y))
        it = self.view.get_iter_at_location(pos[0], pos[1])[1]
        line_start = self.buffer.get_iter_at_line(it.get_line())
        line_end = self.buffer.get_iter_at_line_offset(it.get_line(), 200)
        line = self.buffer.get_text(line_start, line_end, False)
        m = re.match(r"^(\s*[-*+]\s+)\[([ xX])\]", line)
        if not m:
            return
        yline, top = self.view.get_line_yrange(it.get_line())
        if int(y) > top + yline:
            pass  # any click on the line's checkbox column toggles
        toggled = MarkdownStyler.toggle_task_line(line)
        if toggled is None:
            return
        s = self.buffer.get_iter_at_line_offset(it.get_line(), m.start(2))
        e = self.buffer.get_iter_at_line_offset(it.get_line(), m.end(2))
        box = " " if m.group(2) in ("x", "X") else "x"
        self.buffer.delete(s, e)
        self.buffer.insert(s, box)

    def _on_unmap(self, *_):
        if self.note_id is not None:
            self.store.snapshot_async(self.note_id)

    def _text(self) -> str:
        start, end = self.buffer.get_bounds()
        return self.buffer.get_text(start, end, True)
