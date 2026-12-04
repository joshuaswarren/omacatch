"""Default storage/config locations."""

from __future__ import annotations

import json
import os
from pathlib import Path

STATE_DIR = Path(os.environ.get("OMASPOOL_STATE_DIR",
                                "~/.local/state/omaspool")).expanduser()
CONFIG_DIR = Path(os.environ.get("OMASPOOL_CONFIG_DIR",
                                 "~/.config/omaspool")).expanduser()


def db_path() -> Path:
    return STATE_DIR / "omaspool.db"


def load_config() -> dict:
    p = CONFIG_DIR / "config.json"
    if not p.exists():
        return {}
    return json.loads(p.read_text())
