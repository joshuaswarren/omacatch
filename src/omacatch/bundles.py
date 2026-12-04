"""Action export/import as JSON bundles, plus the built-in starter pack.

A bundle is a JSON file: {"format": "omacatch-actions/1", "actions":
[{"name": ..., "steps": [...]}]}. Import upserts by name — re-importing the
pack is a no-op, so the starter pack is safe to init on every launch.

Starter pack (all safe by construction):
- Copy — clipboard [[body]]
- Copy Title And Body — clipboard "[[title]]\n\n[[body]]"
- Save To Obsidian Vault — export [[title]].md into ~/Obsidian (dir created)
- Append To Daily Note — shell append into ~/Notes/daily-[[date]].md; the
  command carries only [[date]] (never note content) and the body rides stdin
- Open URL — interactive placeholder opening https://omacatch.invalid
- Run Shell — interactive placeholder the user fills in
- Run Python — interactive placeholder the user fills in
"""

from __future__ import annotations

import json
import os

from .store import Store

FORMAT = "omacatch-actions/1"

STARTER_PACK = [
    {"name": "Copy", "steps": [{"type": "clipboard", "text": "[[body]]"}]},
    {"name": "Copy Title And Body",
     "steps": [{"type": "clipboard", "text": "[[title]]\n\n[[body]]"}]},
    {"name": "Save To Obsidian Vault",
     "steps": [{"type": "shell",
                "command": "mkdir -p \"$HOME/Obsidian\"",
                "capture": False},
               {"type": "export", "path": "$HOME/Obsidian/[[title]].md"}]},
    {"name": "Append To Daily Note",
     "steps": [{"type": "shell",
                "command": "mkdir -p \"$HOME/Notes\" &&"
                           " cat >> \"$HOME/Notes/daily-[[date]].md\"",
                "capture": False}]},
    {"name": "Open URL",
     "steps": [{"type": "open-url", "url": "https://omacatch.invalid"}]},
    {"name": "Run Shell", "steps": [{"type": "shell", "command": "true"}]},
    {"name": "Run Python", "steps": [{"type": "script", "code": "pass"}]},
]


def export_bundles(store: Store, path: str) -> int:
    actions = store.actions()
    bundle = {"format": FORMAT,
              "actions": [store.action(a["id"]) for a in actions]}
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(bundle, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    return len(bundle["actions"])


def import_bundles(store: Store, path: str) -> int:
    with open(path) as f:
        bundle = json.load(f)
    count = 0
    for action in bundle.get("actions", []):
        store.save_action(action["name"], action["steps"])
        count += 1
    return count


def init_starter_pack(store: Store) -> int:
    """Idempotent: existing names keep their edited steps."""
    count = 0
    for action in STARTER_PACK:
        if store.action(action["name"]) is None:
            store.save_action(action["name"], action["steps"])
            count += 1
    return count
