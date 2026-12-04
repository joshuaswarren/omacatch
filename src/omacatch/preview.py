"""Preview pane: WebKitGTK when present, Pango-text fallback otherwise.

The rendering lives in markdown_view.py (pure, tested headless); this module
is the GTK wrapper and updates only derived view state — never the store.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gtk, Pango

from .markdown_view import md_to_html, md_to_pango


class PreviewPane(Gtk.Box):
    """Read-only preview; updates on demand, never persists."""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._label = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                xalign=0.0, yalign=0.0,
                                margin_top=8, margin_bottom=8,
                                margin_start=8, margin_end=8,
                                selectable=True)
        scroll = Gtk.ScrolledWindow(child=self._label)
        scroll.set_vexpand(True)
        self._webview = None
        try:
            gi.require_version("WebKit", "6.0")
            from gi.repository import WebKit

            self._webview = WebKit.WebView()
            self.append(self._webview)
        except (ValueError, ImportError):
            self.append(scroll)

    def show_markdown(self, text: str) -> None:
        if self._webview is not None:
            self._webview.load_html(md_to_html(text), None)
        else:
            self._label.set_markup(md_to_pango(text) or "<i>(empty)</i>")
