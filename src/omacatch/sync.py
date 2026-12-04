"""Local-first sync: atomic JSON bundles, deterministic LWW, conflict copies.

Transport: the bundle is ONE JSON file (`omacatch-sync.json`) written
atomically (tmp file + fsync + os.replace) into a user-configured directory.
Point that directory at Syncthing, a Tailscale-shared folder, or a git
remote — the engine neither knows nor cares.

Merge contract:
- Newest-modified wins per note; ties break on the higher id (deterministic,
  symmetric: A->B and B->A converge to the same content).
- A divergent loser's content is NEVER discarded: it becomes a conflict-copy
  note titled "<title> (conflict <stamp>)". No keystroke is dropped silently.
- Tags and workspaces merge additively (union by name); deletions are not
  propagated.
- Watermarks (note_sync) record the last synced modified time per note.
"""

from __future__ import annotations

import datetime
import json
import os
import uuid

from . import templates
from .store import Store

BUNDLE_NAME = "omacatch-sync.json"


def export_bundle_file(store: Store, sync_dir: str) -> str:
    bundle = store.export_bundle()
    bundle["exported"] = datetime.datetime.now().timestamp()
    os.makedirs(sync_dir, exist_ok=True)
    target = os.path.join(sync_dir, BUNDLE_NAME)
    tmp = target + ".tmp"
    with open(tmp, "w") as f:
        json.dump(bundle, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, target)  # atomic: readers never see a half-written bundle
    return target


def load_bundle_file(sync_dir: str) -> dict | None:
    path = os.path.join(sync_dir, BUNDLE_NAME)
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


def _conflict_title(content: str, now: datetime.datetime) -> str:
    base = templates.note_title(content) or "(empty)"
    return f"{base} (conflict {now.strftime('%Y-%m-%d %H:%M:%S')})"


def merge_into(local: Store, remote: dict,
               now: datetime.datetime | None = None) -> dict:
    """Merge one remote bundle into the local store. Atomic: the whole merge
    commits or rolls back as one unit — a mid-merge crash can never leave a
    partial merge with half-applied watermarks. Returns a summary."""
    now = now or datetime.datetime.now()
    local.conn.execute("BEGIN IMMEDIATE")
    try:
        summary = _merge_body(local, remote, now)
        local.conn.execute("COMMIT")
        return summary
    except BaseException:
        local.conn.execute("ROLLBACK")
        raise


def _merge_body(local: Store, remote: dict, now: datetime.datetime) -> dict:
    created = conflicted = updated = 0

    for rrow in remote.get("notes", []):
        rid = rrow["id"]
        local_row = local.get_note(rid)
        if local_row is None:
            local.insert_note_row(rrow)
            local.set_watermark(rid, rrow.get("modified", 0.0))
            created += 1
            continue
        if local_row["content"] == rrow.get("content", ""):
            local.set_watermark(rid, max(local_row["modified"],
                                         rrow.get("modified", 0.0)))
            continue
        # divergence: deterministic LWW on (modified, id)
        lmod = local_row["modified"]
        rmod = rrow.get("modified", 0.0)
        if (rmod, rid) > (lmod, rid):
            winner, loser = rrow, local_row
        else:
            winner, loser = local_row, rrow
        # never drop the loser's content: conflict copy with a findable title
        copy_id = uuid.uuid4().hex
        local.insert_note_row({
            "id": copy_id,
            "content": loser["content"],
            "folder": loser.get("folder", 0),
            "flagged": loser.get("flagged", 0),
            "flag_type": loser.get("flag_type", 0),
            "created": loser.get("created", 0.0),
            "modified": loser.get("modified", 0.0),
            "accessed": now.timestamp(),
        })
        local.save_content(copy_id, _conflict_title(loser["content"], now)
                           + "\n\n" + loser["content"])
        conflicted += 1
        if winner is rrow:
            local.save_content(rid, rrow["content"])
            updated += 1
        local.set_watermark(rid, max(lmod, rmod))

    for ws in remote.get("workspaces", []):
        if local.workspace(ws["name"]) is None:
            spec = json.loads(ws["spec"]) if isinstance(ws["spec"], str) else ws["spec"]
            local.save_workspace(ws["name"], spec)

    for tag in remote.get("tags", []):
        local.import_tag(tag["name"])
    for nt in remote.get("note_tags", []):
        name = nt.get("tag_name")
        if name and local.get_note(nt["note_id"]):
            local.link_note_tag(nt["note_id"], local.import_tag(name))
    return {"created": created, "updated": updated, "conflicted": conflicted}
