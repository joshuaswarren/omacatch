#!/usr/bin/env python3
"""Count Python-app notes that have not provably reached the sync service.

The native store does not read the Python database, so cutover must know whether
any local note is newer than the last synced version recorded for it. This check
opens the database read-only and never checkpoints or repairs it.
"""

from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import sys
from urllib.parse import quote


def legacy_db() -> Path:
    state = Path(os.environ.get("OMACATCH_STATE_DIR", "~/.local/state/omacatch")).expanduser()
    return state / "omacatch.db"


def main() -> int:
    path = legacy_db()
    if not path.exists():
        print(0)
        return 0

    uri = "file:" + quote(str(path), safe="/") + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        try:
            conn.execute("PRAGMA query_only=ON")
            has_notes = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='notes'"
            ).fetchone()
            if has_notes is None:
                print(0)
                return 0
            has_marks = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='note_sync'"
            ).fetchone()
            if has_marks is None:
                count = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
            else:
                count = conn.execute(
                    "SELECT COUNT(*) FROM notes n "
                    "LEFT JOIN note_sync s ON s.id = n.id "
                    "WHERE s.id IS NULL OR n.modified > s.last_synced"
                ).fetchone()[0]
        finally:
            conn.close()
    except (OSError, sqlite3.Error) as e:
        print(f"check-legacy-sync: cannot inspect {path}: {e}", file=sys.stderr)
        return 1

    print(count)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
