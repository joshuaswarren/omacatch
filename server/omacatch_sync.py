#!/usr/bin/env python3
"""Omacatch sync service: bearer-token HTTP over the omacatch-sync/1 bundle.

One endpoint pair, Python stdlib only (no third-party dependency):

  GET  /v1/sync    -> the current merged bundle, X-Revision: <n>, ETag "rev-<n>";
                      If-None-Match with the current revision answers 304.
  POST /v1/sync    -> body: a client bundle (omacatch-sync/1). The service
                      merges it into the stored bundle with the same
                      deterministic rule the desktop uses — newest modified
                      wins, ties break on the higher id, and a divergent
                      loser's content ALWAYS survives as a conflict-copy note
                      titled "<title> (conflict <UTC stamp>)" — bumps the
                      revision, persists the merged bundle atomically (tmp +
                      fsync + os.replace), and answers with the merged bundle
                      plus X-Revision. The client merges that answer into its
                      local store, so both sides converge.

Auth: every request needs "Authorization: Bearer <token>"; the token is read
from --token-file (first line, stripped) at start and compared with
hmac.compare_digest. Wrong or missing: 401 before any body is read further.

State: --state PATH (JSON) holds {"revision": n, "bundle": {...}}; persisted
atomically after every successful POST, so a restart keeps revision and
content. Run it as a user service on a tailnet host:

  systemctl --user start omacatch-sync
  (packaging/systemd/omacatch-sync.service; default port 8791)
"""

from __future__ import annotations

import argparse
import datetime
import hmac
import json
import os

import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FORMAT = "omacatch-sync/1"
MAX_BODY = 64 * 1024 * 1024  # a bundle is text; refuse absurd sizes early
MAX_REVISIONS_LOG = 0


def note_title(content: str) -> str:
    lines = content.strip().splitlines()
    return lines[0].strip() if lines else ""


def merge_bundles(base: dict, incoming: dict,
                  now: datetime.datetime | None = None) -> tuple[dict, dict]:
    """Merge an incoming client bundle into the stored bundle. Same rule as
    the desktop engine (deterministic, conflict-copy preserving). Returns
    (merged_bundle, summary)."""
    now = now or datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
    notes = {n["id"]: dict(n) for n in base.get("notes", [])}
    created = updated = conflicted = 0
    for rrow in incoming.get("notes", []):
        rid = rrow.get("id") or ""
        if not rid or not isinstance(rrow.get("content"), str):
            continue
        local = notes.get(rid)
        if local is None:
            notes[rid] = _stored(rrow)
            created += 1
            continue
        if local.get("content") == rrow.get("content"):
            continue
        lmod = local.get("modified", 0.0)
        rmod = rrow.get("modified", 0.0)
        if _is_fast_forward(rrow, lmod):
            # the client edited the very version stored here: no conflict
            notes[rid] = _stored(rrow)
            updated += 1
            continue
        if (rmod, rid) > (lmod, rid):
            winner, loser = rrow, local
        else:
            winner, loser = local, rrow
        copy_id = uuid.uuid4().hex
        loser_copy = dict(loser)
        loser_copy["id"] = copy_id
        loser_copy["accessed"] = now.timestamp()
        loser_copy["content"] = (_conflict_title(loser.get("content", ""), now)
                                 + "\n\n" + loser.get("content", ""))
        notes[copy_id] = loser_copy
        conflicted += 1
        if winner is rrow:
            notes[rid] = _stored(rrow)
            updated += 1
        else:
            notes[rid] = dict(local)

    tag_names = {t["name"] for t in base.get("tags", [])}
    tags = list(base.get("tags", []))
    tag_ids = {t["name"]: t["id"] for t in tags}
    note_tags = {(t["note_id"], t["tag_name"]) for t in base.get("note_tags", [])}
    for nt in incoming.get("note_tags", []):
        name = nt.get("tag_name")
        if name and name not in tag_ids:
            tid = uuid.uuid4().hex
            tags.append({"id": tid, "name": name})
            tag_ids[name] = tid
            tag_names.add(name)
        if name and nt.get("note_id") in notes:
            key = (nt["note_id"], name)
            if key not in note_tags:
                note_tags.add(key)

    workspaces = {w["name"]: w for w in base.get("workspaces", [])}
    for w in incoming.get("workspaces", []):
        if w.get("name") and w["name"] not in workspaces:
            workspaces[w["name"]] = dict(w)

    merged = {
        "format": FORMAT,
        "revision": None,  # filled by the caller
        "exported": now.timestamp(),
        "notes": sorted(notes.values(), key=lambda n: n["id"]),
        "tags": sorted(tags, key=lambda t: t["name"]),
        "note_tags": sorted(
            ({"note_id": nid, "tag_name": name} for nid, name in note_tags),
            key=lambda t: (t["note_id"], t["tag_name"])),
        "workspaces": sorted(workspaces.values(), key=lambda w: w["name"]),
    }
    return merged, {"created": created, "updated": updated, "conflicted": conflicted}


def _is_fast_forward(row: dict, stored_modified) -> bool:
    """True when the client says its edit started from the stored version AND
    the edit moves the stored version forward.

    `base` (optional, per note) is the `modified` the client last synced for
    that note. A client that edited the version this service holds is not in
    conflict with it; without `base` (older clients) the merge stays
    content-only. The incoming `modified` must also be newer than the stored
    one: the stored `modified` is what the next client's `base` is checked
    against, so it may never go backwards. An edit from a client whose clock
    trails takes the conflict-preserving path instead."""
    base = row.get("base")
    modified = row.get("modified")
    numbers = (int, float)
    if isinstance(base, bool) or not isinstance(base, numbers):
        return False
    if isinstance(modified, bool) or not isinstance(modified, numbers):
        return False
    if isinstance(stored_modified, bool) or not isinstance(stored_modified, numbers):
        return False
    return base >= stored_modified and modified > stored_modified


def _stored(row: dict) -> dict:
    """A note row as stored: the client's sync bookkeeping stays out."""
    return {k: v for k, v in row.items() if k != "base"}


def _conflict_title(content: str, now: datetime.datetime) -> str:
    base = note_title(content) or "(empty)"
    return f"{base} (conflict {now.strftime('%Y-%m-%d %H:%M:%S')})"


def validate_bundle(incoming) -> str | None:
    """A clean 400 message for anything that would crash the merge later:
    wrong format, non-dict rows, missing ids, non-string content, non-numeric
    modified timestamps."""
    if not isinstance(incoming, dict):
        return "body must be a JSON object"
    if incoming.get("format") != FORMAT:
        return "body must be an omacatch-sync/1 bundle"
    if not isinstance(incoming.get("notes"), list):
        return "notes must be a list"
    for row in incoming["notes"]:
        if not isinstance(row, dict):
            return "each note must be an object"
        if not isinstance(row.get("id"), str) or not row["id"]:
            return "each note needs a string id"
        if not isinstance(row.get("content"), str):
            return "each note needs string content"
        modified = row.get("modified")
        if modified is not None and not isinstance(modified, (int, float)):
            return "note modified must be a number"
        base = row.get("base")
        if base is not None and (isinstance(base, bool) or not isinstance(base, (int, float))):
            return "note base must be a number"
    if not isinstance(incoming.get("tags", []), list) or \
            not isinstance(incoming.get("note_tags", []), list) or \
            not isinstance(incoming.get("workspaces", []), list):
        return "tags, note_tags and workspaces must be lists"
    for tag in incoming.get("tags", []):
        if not isinstance(tag, dict) or not isinstance(tag.get("name"), str) \
                or not tag["name"]:
            return "each tag needs a string name"
    for nt in incoming.get("note_tags", []):
        if not isinstance(nt, dict) or not isinstance(nt.get("note_id"), str) \
                or not isinstance(nt.get("tag_name"), str):
            return "each note_tags entry needs string note_id and tag_name"
    for ws in incoming.get("workspaces", []):
        if not isinstance(ws, dict) or not isinstance(ws.get("name"), str) \
                or not ws["name"]:
            return "each workspace needs a string name"
        spec = ws.get("spec")
        if spec is not None and not isinstance(spec, (dict, str)):
            return "workspace spec must be an object or string"
    return None


class BundleStore:
    """The stored bundle + revision, persisted atomically on every change."""

    def __init__(self, state_path: str):
        self.path = state_path
        self.lock = threading.Lock()
        self.revision = 0
        self.bundle = {"format": FORMAT, "notes": [], "tags": [],
                       "note_tags": [], "workspaces": []}
        if os.path.exists(state_path):
            with open(state_path) as f:
                data = json.load(f)
            self.revision = int(data.get("revision", 0))
            self.bundle = data.get("bundle") or self.bundle

    def save(self) -> None:
        tmp = self.path + ".tmp"
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(tmp, "w") as f:
            json.dump({"revision": self.revision, "bundle": self.bundle}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def get(self) -> dict:
        with self.lock:
            out = dict(self.bundle)
            out["revision"] = self.revision
            return out

    def merge(self, incoming: dict) -> tuple[dict, dict]:
        with self.lock:
            merged, summary = merge_bundles(self.bundle, incoming)
            self.bundle = merged
            self.revision += 1
            merged["revision"] = self.revision
            self.save()
            return merged, summary


def load_token(path: str) -> str:
    with open(path) as f:
        return f.readline().strip()


class SyncHandler(BaseHTTPRequestHandler):
    server_version = "omacatch-sync/1"
    store: BundleStore = None  # type: ignore[assignment]
    token: str = ""

    def log_message(self, format, *args):  # noqa: A002 - stdlib signature; quiet by default (systemd journal)
        if os.environ.get("OMACATCH_SYNC_VERBOSE"):
            super().log_message(format, *args)

    def _authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return False
        return hmac.compare_digest(header[7:].strip(), self.token)

    def _deny(self) -> None:
        self.send_response(401)
        self.send_header("WWW-Authenticate", "Bearer")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not self._authorized():
            return self._deny()
        if self.path.split("?")[0] != "/v1/sync":
            self.send_error(404)
            return
        bundle = self.store.get()
        revision = bundle.get("revision", 0)
        etag = '"rev-%d"' % revision
        if self.headers.get("If-None-Match", "").strip() == etag:
            self.send_response(304)
            self.send_header("X-Revision", str(revision))
            self.send_header("ETag", etag)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = json.dumps(bundle).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("X-Revision", str(revision))
        self.send_header("ETag", etag)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if not self._authorized():
            return self._deny()
        if self.path.split("?")[0] != "/v1/sync":
            self.send_error(404)
            return
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length or 0)
        except ValueError:
            self.send_error(400, "invalid Content-Length")
            return
        if length <= 0 or length > MAX_BODY:
            self.send_error(400 if length <= MAX_BODY else 413)
            return
        try:
            incoming = json.loads(self.rfile.read(length))
        except ValueError:
            self.send_error(400, "invalid JSON")
            return
        error = validate_bundle(incoming)
        if error:
            self.send_error(400, error)
            return
        merged, summary = self.store.merge(incoming)
        body = json.dumps(merged).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("X-Revision", str(merged["revision"]))
        self.send_header("X-Merge-Created", str(summary["created"]))
        self.send_header("X-Merge-Updated", str(summary["updated"]))
        self.send_header("X-Merge-Conflicted", str(summary["conflicted"]))
        self.send_header("ETag", '"rev-%d"' % merged["revision"])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def make_server(state_path: str, token_path: str, host: str, port: int) -> ThreadingHTTPServer:
    token = load_token(token_path)
    handler = type("Handler", (SyncHandler,), {"store": BundleStore(state_path),
                                               "token": token})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="omacatch tailnet sync service")
    ap.add_argument("--token-file", required=True,
                    help="file whose first line is the bearer token")
    ap.add_argument("--state", required=True,
                    help="path of the persisted bundle JSON")
    ap.add_argument("--host", default="127.0.0.1",
                    help="bind address (tailnet-only hosts may use 0.0.0.0)")
    ap.add_argument("--port", type=int, default=8791)
    args = ap.parse_args(argv)
    server = make_server(args.state, args.token_file, args.host, args.port)
    print(f"omacatch-sync listening on {args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
