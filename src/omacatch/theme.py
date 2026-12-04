"""Omarchy theming for Omacatch: live tokens, every widget styled.

Tokens come from the canonical Omarchy theme file
(~/.local/state/omarchy/current/theme/colors.toml, legacy .config fallback,
OMASPOOL-era env override kept: OMACATCH_THEME_FILE). Without a theme file
the Tokyo Night dark palette is the fallback so the app never renders
unstyled. The CSS is regenerated and re-applied live by ThemeWatcher, which
also drives Adw.StyleManager's color scheme from the theme's `mode`, so
switching any Omarchy dark or light theme restyles the whole app with zero
restart.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

STATE_THEME = Path("~/.local/state/omarchy/current/theme/colors.toml").expanduser()
CONFIG_THEME = Path("~/.config/omarchy/current/theme/colors.toml").expanduser()

# Tokyo Night dark: the fallback palette (same token names as Omarchy).
TOKYO_NIGHT = {
    "mode": "dark",
    "background": "#1a1b26",
    "dark_background": "#16161e",
    "darker_background": "#101014",
    "lighter_background": "#24283b",
    "foreground": "#c0caf5",
    "dark_foreground": "#a9b1d6",
    "light_foreground": "#d5daF0",
    "bright_foreground": "#e0e6ff",
    "muted": "#565f89",
    "accent": "#7aa2f7",
    "selection": "#33467c",
    "red": "#f7768e", "green": "#9ece6a", "yellow": "#e0af68",
    "blue": "#7aa2f7", "magenta": "#bb9af7", "cyan": "#7dcfff",
    "orange": "#ff9e64", "brown": "#c0a182",
}

TOKENS = list(TOKYO_NIGHT)

CSS_TEMPLATE = """
/* chrome */
headerbar {
  background: @background;
  color: @foreground;
  border-bottom: 1px solid @darker_background;
}
headerbar button:not(.suggested-action):not(.destructive-action) {
  background: none; border: none; color: @muted; border-radius: 6px;
  padding: 4px 8px;
}
headerbar button:hover { background: @lighter_background; color: @foreground; }
headerbar button:checked, headerbar button.active {
  background: @selection; color: @bright_foreground;
}
window { background: @background; color: @foreground; }

/* the writing column */
.text-column { background: @background; }
textview { background: none; color: @foreground; caret-color: @accent; }
textview text {
  background: none; color: @foreground;
  caret-color: @accent; selection-background: @selection;
}

/* drawers */
.drawer {
  background: @dark_background;
  border-right: 1px solid @darker_background;
}
.drawer-right {
  background: @dark_background;
  border-left: 1px solid @darker_background;
}
.drawer row { background: none; color: @foreground; border-radius: 6px; }
.drawer row:hover { background: @lighter_background; }
.drawer row:selected { background: @selection; color: @bright_foreground; }
.drawer label.muted { color: @muted; }

/* status bar */
.statusbar {
  background: @background;
  border-top: 1px solid @darker_background;
  color: @muted;
  font-size: 9pt;
  padding: 2px 10px;
}
.statusbar label { color: @muted; }
.statusbar .accent { color: @accent; }

/* tag pills */
.tagpill {
  padding: 1px 8px; border-radius: 9px;
  background: @lighter_background; color: @foreground;
  border: none; font-size: 9pt;
}
.tagpill:hover { background: @selection; }
.tagentry { background: none; border: none; color: @foreground; }
.tagentry > placeholder { color: @muted; }

/* entries and search */
entry, text > placeholder { color: @foreground; }
entry { background: @dark_background; border: 1px solid @darker_background;
        border-radius: 6px; color: @foreground; }
entry:focus-within { border-color: @accent; }
entry > image { color: @muted; }

/* lists */
list { background: none; color: @foreground; }
row { background: none; }
row:hover { background: @lighter_background; }
row:selected { background: @selection; }

/* scrollbars: quiet */
scrollbar { background: none; }
scrollbar slider { background: @darker_background; border-radius: 4px; }
scrollbar slider:hover { background: @muted; }

/* dialogs */
dialog { background: @background; color: @foreground; }
.dialog-label { color: @muted; }

/* markdown in-buffer colors */
.textview .mk-heading { weight: bold; }
.textview .mk-emph { italic: true; }
.textview .mk-strong { weight: bold; }
.textview .mk-code { font-family: monospace; background: @dark_background; }
.textview .mk-link { color: @accent; underline: single; }
.textview .mk-muted { color: @muted; }
.textview .mk-done { color: @muted; strikethrough: true; }
"""


def theme_path() -> Path:
    env = os.environ.get("OMACATCH_THEME_FILE")
    if env:
        return Path(env).expanduser()
    if STATE_THEME.exists():
        return STATE_THEME
    return CONFIG_THEME


def load_colors(path: Path | None = None) -> dict[str, str]:
    p = path or theme_path()
    try:
        with open(p, "rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return dict(TOKYO_NIGHT)
    colors = {k: str(v) for k, v in data.items() if k in TOKENS}
    for missing, fallback in TOKYO_NIGHT.items():
        colors.setdefault(missing, fallback)  # partial themes still fully styled
    return colors


def define_color_css(colors: dict[str, str]) -> str:
    lines = [f"@define-color {name} {value};" for name, value in colors.items()]
    return "\n".join(lines) + CSS_TEMPLATE


def theme_css(path: Path | None = None) -> str:
    return define_color_css(load_colors(path))


def is_dark(colors: dict[str, str]) -> bool:
    return colors.get("mode", "dark") != "light"


class ThemeWatcher:
    """Reload the CSS and keep Adw's color scheme in step with `mode`."""

    def __init__(self, provider, apply_css):
        from gi.repository import Gio

        self._provider = provider
        self._apply_css = apply_css
        self._path = theme_path()
        self._monitor = Gio.File.new_for_path(str(self._path)).monitor_file(
            Gio.FileMonitorFlags.NONE, None)
        self._dir_monitor = Gio.File.new_for_path(str(self._path.parent)).monitor_directory(
            Gio.FileMonitorFlags.NONE, None)
        self._monitor.connect("changed", self._on_change)
        self._dir_monitor.connect("changed", self._on_change)
        self._sync_style_manager()

    def _sync_style_manager(self):
        try:
            from gi.repository import Adw

            colors = load_colors()
            manager = Adw.StyleManager.get_default()
            manager.set_color_scheme(
                Adw.ColorScheme.FORCE_DARK if is_dark(colors) else Adw.ColorScheme.FORCE_LIGHT)
        except (ImportError, ValueError):
            pass  # headless / older libadwaita

    def _on_change(self, *_) -> None:
        css = theme_css()
        self._provider.load_from_data(css.encode())
        self._sync_style_manager()
        self._apply_css()
