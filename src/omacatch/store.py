"""Omacatch persistence layer.

The contract: every keystroke is committed before the editor is allowed to
care. SQLite in WAL mode with synchronous=FULL; one transaction per change.
Crash recovery is SQLite's job; ours is to never batch, never debounce, and
never hold the only copy of content in memory.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from pathlib import Path

INBOX = 0
ARCHIVE = 1
TRASH = 2

MAX_REVISIONS = 200

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id TEXT PRIMARY KEY,
    content TEXT NOT NULL DEFAULT '',
    flagged INTEGER NOT NULL DEFAULT 0,
    flag_type INTEGER NOT NULL DEFAULT 0,
    folder INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL,
    modified REAL NOT NULL,
    accessed REAL NOT NULL,
    lat REAL,
    lon REAL
);
CREATE TABLE IF NOT EXISTS note_revisions (
    note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    content TEXT NOT NULL,
    saved_at REAL NOT NULL,
    PRIMARY KEY (note_id, seq)
);
CREATE TABLE IF NOT EXISTS tags (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS note_tags (
    note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
    tag_id TEXT NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (note_id, tag_id)
);
CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    spec TEXT NOT NULL DEFAULT '{}'
);
CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
    content, content='notes', content_rowid='rowid'
);
CREATE TRIGGER IF NOT EXISTS notes_fts_insert AFTER INSERT ON notes BEGIN
    INSERT INTO notes_fts(rowid, content) VALUES (new.rowid, new.content);
END;
CREATE TRIGGER IF NOT EXISTS notes_fts_delete AFTER DELETE ON notes BEGIN
    INSERT INTO notes_fts(notes_fts, rowid, content)
    VALUES ('delete', old.rowid, old.content);
END;
CREATE TRIGGER IF NOT EXISTS notes_fts_update AFTER UPDATE ON notes BEGIN
    INSERT INTO notes_fts(notes_fts, rowid, content)
    VALUES ('delete', old.rowid, old.content);
    INSERT INTO notes_fts(rowid, content) VALUES (new.rowid, new.content);
END;
CREATE TABLE IF NOT EXISTS actions (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    steps TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS action_runs (
    id TEXT PRIMARY KEY,
    action_id TEXT NOT NULL,
    note_id TEXT,
    started REAL NOT NULL,
    duration_ms INTEGER NOT NULL,
    status TEXT NOT NULL,
    log TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS note_sync (
    id TEXT PRIMARY KEY,
    last_synced REAL NOT NULL
);
"""


class Store:
    """Open (creating if needed) one SQLite database. All SQL lives here."""

    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        # FULL: fsync on every commit. Survives process kill AND kernel panic
        # on hardware that honors fsync. Cost is the product's reason to exist.
        self.conn.execute("PRAGMA synchronous=FULL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA wal_autocheckpoint=1000")
        self.conn.executescript(SCHEMA)
        # FTS5 requires the module at open time; fail loudly if the build lacks it.
        self.conn.execute("SELECT 1 FROM notes_fts LIMIT 1")
        self.writer = None

    def attach_writer(self):
        """Spawn the background WriteQueue on this database's path."""
        from .writer import WriteQueue

        self.writer = WriteQueue(self.path)
        return self.writer

    def close(self, checkpoint: bool = True) -> None:
        if self.writer is not None:
            self.writer.close()
            self.writer = None
        if checkpoint:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.conn.close()

    # -- queued variants ---------------------------------------------------
    # Same statements as the inline methods, routed through the WriteQueue so
    # the GTK thread never waits on an fsync. FIFO order on the writer's own
    # connection keeps create/save/purge causally consistent.

    def _route(self, method: str, *args):
        if self.writer is not None:
            return getattr(self.writer, method)(*args)
        return getattr(self, method)(*args)

    def create_note_async(self, content: str = "", folder: int = INBOX,
                          lat: float | None = None, lon: float | None = None) -> str:
        return self._route("create_note", content, folder, lat, lon)

    def save_content_async(self, note_id: str, content: str) -> None:
        self._route("save_content", note_id, content)

    def touch_accessed_async(self, note_id: str) -> None:
        self._route("touch_accessed", note_id)

    def set_folder_async(self, note_id: str, folder: int) -> None:
        self._route("set_folder", note_id, folder)

    def set_flag_async(self, note_id: str, flagged: bool, flag_type: int = 0) -> None:
        self._route("set_flag", note_id, flagged, flag_type)

    def delete_note_async(self, note_id: str) -> None:
        self._route("delete_note", note_id)

    def purge_empty_notes_async(self, keep_id: str | None = None) -> None:
        self._route("purge_empty_notes", keep_id)

    def snapshot_async(self, note_id: str) -> None:
        self._route("snapshot", note_id)

    # Queued-but-uncommitted saves: readers overlay these so a fast
    # switch/reactivate never renders a stale committed row.
    def pending_content(self, note_id: str) -> str | None:
        w = self.writer
        return w.pending_content(note_id) if w is not None else None

    def latest_pending(self) -> str | None:
        w = self.writer
        return w.latest_pending() if w is not None else None

    # -- notes -----------------------------------------------------------

    def create_note(self, content: str = "", folder: int = INBOX,
                    lat: float | None = None, lon: float | None = None) -> str:
        note_id = uuid.uuid4().hex
        now = time.time()
        self.conn.execute(
            "INSERT INTO notes (id, content, folder, created, modified, accessed, lat, lon)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (note_id, content, folder, now, now, now, lat, lon),
        )
        return note_id

    def get_note(self, note_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
        return dict(row) if row else None

    def touch_accessed(self, note_id: str) -> None:
        self.conn.execute("UPDATE notes SET accessed = ? WHERE id = ?",
                          (time.time(), note_id))

    def save_content(self, note_id: str, content: str) -> None:
        """Commit one buffer state. Call this per keystroke. No debounce.

        One statement, autocommitted (isolation_level=None): SQLite does the
        fsync (synchronous=FULL) before this call returns.
        """
        now = time.time()
        self.conn.execute(
            "UPDATE notes SET content = ?, modified = ?, accessed = ?"
            " WHERE id = ?",
            (content, now, now, note_id),
        )

    def set_folder(self, note_id: str, folder: int) -> None:
        self.conn.execute("UPDATE notes SET folder = ? WHERE id = ?", (folder, note_id))

    def set_flag(self, note_id: str, flagged: bool, flag_type: int = 0) -> None:
        self.conn.execute("UPDATE notes SET flagged = ?, flag_type = ? WHERE id = ?",
                          (int(flagged), flag_type, note_id))

    def delete_note(self, note_id: str) -> None:
        self.conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))

    def list_notes(self, folder: int | None = INBOX, flagged: bool | None = None,
                   tag: str | None = None, order: str = "modified DESC",
                   folders: list[int] | None = None,
                   tags: list[str] | None = None,
                   tag_match: str = "any") -> list[dict]:
        """List notes; `folders`/`tags`/`tag_match` implement a workspace spec.

        SQL pieces and their arguments are appended in the same order so the
        placeholder positions always match.
        """
        sql = "SELECT DISTINCT n.* FROM notes n"
        args: list = []
        wheres: list[str] = []
        if tag is not None:
            tags = [tag]
        if tags:
            marks = ','.join('?' * len(tags))
            sql += (f" JOIN note_tags nt ON nt.note_id = n.id"
                    f" JOIN tags t ON t.id = nt.tag_id AND t.name IN ({marks})")
            args.extend(tags)
        if folders:
            wheres.append(f"n.folder IN ({','.join('?' * len(folders))})")
            args.extend(folders)
        elif folder is not None:
            wheres.append("n.folder = ?")
            args.append(folder)
        if flagged is not None:
            wheres.append("n.flagged = ?")
            args.append(int(flagged))
        if wheres:
            sql += " WHERE " + " AND ".join(wheres)
        if tags and tag_match == "all":
            sql += f" GROUP BY n.id HAVING COUNT(DISTINCT t.name) = {len(tags)}"
        sql += f" ORDER BY {order}"
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    # -- revisions -------------------------------------------------------

    def snapshot(self, note_id: str) -> int:
        """Persist the current content as a revision; cap history per note."""
        note = self.get_note(note_id)
        if note is None:
            raise KeyError(note_id)
        seq = self.conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM note_revisions WHERE note_id = ?",
            (note_id,),
        ).fetchone()[0]
        self.conn.execute(
            "INSERT INTO note_revisions (note_id, seq, content, saved_at) VALUES (?, ?, ?, ?)",
            (note_id, seq, note["content"], time.time()),
        )
        self.conn.execute(
            "DELETE FROM note_revisions WHERE note_id = ? AND seq <= ?",
            (note_id, seq - MAX_REVISIONS),
        )
        return seq

    def revisions(self, note_id: str) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT seq, content, saved_at FROM note_revisions WHERE note_id = ?"
            " ORDER BY seq DESC", (note_id,)).fetchall()]

    def restore_revision(self, note_id: str, seq: int) -> None:
        row = self.conn.execute(
            "SELECT content FROM note_revisions WHERE note_id = ? AND seq = ?",
            (note_id, seq)).fetchone()
        if row is None:
            raise KeyError(seq)
        self.snapshot(note_id)
        self.save_content(note_id, row["content"])

    # -- tags ------------------------------------------------------------

    def add_tag(self, note_id: str, name: str) -> None:
        row = self.conn.execute("SELECT id FROM tags WHERE name = ?", (name,)).fetchone()
        tag_id = row["id"] if row else uuid.uuid4().hex
        if row is None:
            self.conn.execute("INSERT INTO tags (id, name) VALUES (?, ?)", (tag_id, name))
        self.conn.execute(
            "INSERT OR IGNORE INTO note_tags (note_id, tag_id) VALUES (?, ?)",
            (note_id, tag_id))

    def remove_tag(self, note_id: str, name: str) -> None:
        self.conn.execute(
            "DELETE FROM note_tags WHERE note_id = ? AND tag_id ="
            " (SELECT id FROM tags WHERE name = ?)", (note_id, name))

    def note_tags(self, note_id: str) -> list[str]:
        return [r["name"] for r in self.conn.execute(
            "SELECT t.name FROM tags t JOIN note_tags nt ON nt.tag_id = t.id"
            " WHERE nt.note_id = ? ORDER BY t.name", (note_id,)).fetchall()]

    def rename_tag(self, old: str, new: str) -> bool:
        """Rename a tag; returns False (and changes nothing) if `new` exists."""
        row = self.conn.execute("SELECT id FROM tags WHERE name = ?", (new,)).fetchone()
        if row is not None:
            return False
        self.conn.execute("UPDATE tags SET name = ? WHERE name = ?", (new, old))
        return True

    def all_tags(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT t.id, t.name, COUNT(nt.note_id) AS count FROM tags t"
            " LEFT JOIN note_tags nt ON nt.tag_id = t.id GROUP BY t.id"
            " HAVING count > 0 ORDER BY t.name").fetchall()]

    # -- workspaces ------------------------------------------------------

    def save_workspace(self, name: str, spec: dict) -> str:
        row = self.conn.execute("SELECT id FROM workspaces WHERE name = ?", (name,)).fetchone()
        if row:
            self.conn.execute("UPDATE workspaces SET spec = ? WHERE id = ?",
                              (json.dumps(spec), row["id"]))
            return row["id"]
        ws_id = uuid.uuid4().hex
        self.conn.execute("INSERT INTO workspaces (id, name, spec) VALUES (?, ?, ?)",
                          (ws_id, name, json.dumps(spec)))
        return ws_id

    def workspaces(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM workspaces ORDER BY name").fetchall()]

    def workspace(self, name: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM workspaces WHERE name = ?", (name,)).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["spec"] = json.loads(out["spec"])
        return out

    # -- actions ---------------------------------------------------------

    def save_action(self, name: str, steps: list[dict], action_id: str | None = None) -> str:
        row = self.conn.execute(
            "SELECT id FROM actions WHERE name = ?", (name,)).fetchone()
        if row:
            action_id = row["id"]
            self.conn.execute("UPDATE actions SET steps = ? WHERE id = ?",
                              (json.dumps(steps), action_id))
        elif action_id:
            self.conn.execute("INSERT INTO actions (id, name, steps) VALUES (?, ?, ?)",
                              (action_id, name, json.dumps(steps)))
        else:
            action_id = action_id or uuid.uuid4().hex
            self.conn.execute("INSERT INTO actions (id, name, steps) VALUES (?, ?, ?)",
                              (action_id, name, json.dumps(steps)))
        return action_id

    def action(self, action_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM actions WHERE id = ?", (action_id,)).fetchone()
        if row is None:
            row = self.conn.execute("SELECT * FROM actions WHERE name = ?",
                                    (action_id,)).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["steps"] = json.loads(out["steps"])
        return out

    def actions(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT id, name FROM actions ORDER BY name").fetchall()]

    def delete_action(self, action_id: str) -> None:
        self.conn.execute("DELETE FROM actions WHERE id = ?", (action_id,))

    def log_run(self, action_id: str, note_id: str | None, started: float,
                duration_ms: int, status: str, log: str) -> str:
        run_id = uuid.uuid4().hex
        self.conn.execute(
            "INSERT INTO action_runs (id, action_id, note_id, started, duration_ms,"
            " status, log) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (run_id, action_id, note_id, started, duration_ms, status, log[-4000:]))
        return run_id

    def runs(self, limit: int = 50) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM action_runs ORDER BY started DESC LIMIT ?",
            (limit,)).fetchall()]

    # -- sync ------------------------------------------------------------

    def insert_note_row(self, row: dict) -> None:
        """Insert a full note row preserving its id (FTS triggers fire)."""
        self.conn.execute(
            "INSERT INTO notes (id, content, flagged, flag_type, folder, created,"
            " modified, accessed, lat, lon) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (row["id"], row["content"], row.get("flagged", 0),
             row.get("flag_type", 0), row.get("folder", 0), row.get("created", 0.0),
             row.get("modified", 0.0), row.get("accessed", 0.0),
             row.get("lat"), row.get("lon")))

    def export_bundle(self) -> dict:
        notes = [dict(r) for r in self.conn.execute("SELECT * FROM notes").fetchall()]
        tags = [dict(r) for r in self.conn.execute(
            "SELECT t.id, t.name FROM tags t").fetchall()]
        note_tags = [dict(r) for r in self.conn.execute(
            "SELECT nt.note_id, t.name AS tag_name FROM note_tags nt"
            " JOIN tags t ON t.id = nt.tag_id").fetchall()]
        workspaces = [dict(r) for r in self.conn.execute(
            "SELECT id, name, spec FROM workspaces").fetchall()]
        return {"format": "omacatch-sync/1", "notes": notes, "tags": tags,
                "note_tags": note_tags, "workspaces": workspaces}

    def import_tag(self, name: str) -> str:
        row = self.conn.execute("SELECT id FROM tags WHERE name = ?", (name,)).fetchone()
        if row:
            return row["id"]
        tag_id = uuid.uuid4().hex
        self.conn.execute("INSERT INTO tags (id, name) VALUES (?, ?)", (tag_id, name))
        return tag_id

    def link_note_tag(self, note_id: str, tag_id: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO note_tags (note_id, tag_id) VALUES (?, ?)",
            (note_id, tag_id))

    def watermark(self, note_id: str) -> float | None:
        row = self.conn.execute(
            "SELECT last_synced FROM note_sync WHERE id = ?", (note_id,)).fetchone()
        return row["last_synced"] if row else None

    def set_watermark(self, note_id: str, last_synced: float) -> None:
        self.conn.execute(
            "INSERT INTO note_sync (id, last_synced) VALUES (?, ?)"
            " ON CONFLICT(id) DO UPDATE SET last_synced = excluded.last_synced",
            (note_id, last_synced))

    def purge_empty_notes(self, keep_id: str | None = None) -> int:
        """Delete never-typed notes (empty content), keeping `keep_id`.
        Returns the number removed."""
        cur = self.conn.execute(
            "DELETE FROM notes WHERE TRIM(content, ' \n\t\r') = ''"
            " AND id != COALESCE(?, '')",
            (keep_id,))
        return cur.rowcount

    def latest_active(self) -> dict | None:
        """The most recently touched typed note (any folder), None when none.

        Untyped rows are excluded unconditionally: an empty note must never be
        reopened, and the exclusion cannot depend on whether a queued purge
        has committed yet."""
        row = self.conn.execute(
            "SELECT * FROM notes WHERE TRIM(content, ' \n\t\r') != ''"
            " ORDER BY accessed DESC LIMIT 1").fetchone()
        return dict(row) if row else None

    def set_accessed(self, note_id: str, when: float) -> None:
        self.conn.execute("UPDATE notes SET accessed = ? WHERE id = ?",
                          (when, note_id))

    # -- search ----------------------------------------------------------

    def search(self, query: str, limit: int = 100) -> list[dict]:
        """FTS5 match; every token matches as a prefix ("fox" finds "foxes").

        Empty query returns nothing rather than everything. Tokens are quoted
        with embedded quotes doubled, so user input can neither terminate the
        string nor inject FTS operators (a token containing OR stays literal).
        """
        tokens = query.split()
        if not tokens:
            return []
        match = " ".join(f'"{t.replace(chr(34), chr(34) * 2)}"*' for t in tokens)
        rows = self.conn.execute(
            "SELECT n.* FROM notes_fts f JOIN notes n ON n.rowid = f.rowid"
            " WHERE notes_fts MATCH ? ORDER BY rank LIMIT ?",
            (match, limit)).fetchall()
        return [dict(r) for r in rows]
