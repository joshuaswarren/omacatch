"""Omarchy theme loading for Omacatch.

Reads the canonical Omarchy theme file and turns its color tokens into GTK CSS
`@define-color` rules. The parser here is pure Python (tomllib) and testable
headless; the live-reload wiring lives in ThemeWatcher, which needs GTK.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

# Canonical Omarchy path (quattro); the .config path is a legacy fallback.
STATE_THEME = Path("~/.local/state/omarchy/current/theme/colors.toml").expanduser()
CONFIG_THEME = Path("~/.config/omarchy/current/theme/colors.toml").expanduser()

# Token name -> CSS variable name we expose.
TOKENS = [
    "mode",
    "background",
    "dark_background",
    "darker_background",
    "lighter_background",
    "foreground",
    "dark_foreground",
    "light_foreground",
    "bright_foreground",
    "muted",
    "accent",
    "selection",
    "red", "green", "yellow", "blue", "magenta", "cyan", "orange", "brown",
]

CSS_TEMPLATE = """
progress { border-radius: 0; }
entry > placeholder { color: @muted; }
:not(selected) { }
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
    with open(p, "rb") as f:
        data = tomllib.load(f)
    return {k: str(v) for k, v in data.items() if k in TOKENS}


def define_color_css(colors: dict[str, str]) -> str:
    lines = [f"@define-color {name} {value};" for name, value in colors.items()]
    return "\n".join(lines) + CSS_TEMPLATE


def theme_css(path: Path | None = None) -> str:
    return define_color_css(load_colors(path))


def is_dark(colors: dict[str, str]) -> bool:
    return colors.get("mode", "dark") != "light"


class ThemeWatcher:
    """Reload the CSS provider whenever Omarchy's theme file changes.

    GTK imports are deferred so headless tests can import the module for the
    pure functions above.
    """

    def __init__(self, provider, apply_css):
        from gi.repository import Gio  # noqa: deferred GTK import

        self._gio = Gio
        self._provider = provider
        self._apply_css = apply_css
        self._path = theme_path()
        self._monitor = Gio.File.new_for_path(str(self._path)).monitor_file(
            Gio.FileMonitorFlags.NONE, None
        )
        self._dir_monitor = Gio.File.new_for_path(str(self._path.parent)).monitor_directory(
            Gio.FileMonitorFlags.NONE, None
        )
        self._monitor.connect("changed", self._on_change)
        self._dir_monitor.connect("changed", self._on_change)

    def _on_change(self, *_) -> None:
        try:
            css = theme_css()
        except (OSError, tomllib.TOMLDecodeError):
            return  # half-written theme file; the next event will be valid
        self._provider.load_from_data(css.encode())
        self._apply_css()
