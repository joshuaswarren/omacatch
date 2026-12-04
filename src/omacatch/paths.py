"""Default storage/config locations."""

from __future__ import annotations

import json
import os
from pathlib import Path

STATE_DIR = Path(os.environ.get("OMACATCH_STATE_DIR",
                                "~/.local/state/omacatch")).expanduser()
CONFIG_DIR = Path(os.environ.get("OMACATCH_CONFIG_DIR",
                                 "~/.config/omacatch")).expanduser()


def db_path() -> Path:
    return STATE_DIR / "omacatch.db"


def load_config() -> dict:
    p = CONFIG_DIR / "config.json"
    if not p.exists():
        return {}
    return json.loads(p.read_text())
