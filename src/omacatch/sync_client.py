"""Live tailnet sync client for the omacatch-sync/1 HTTP service.

Pure-stdlib client (urllib), testable headless against the in-process
server. The GUI owns the timing: a push is debounced 2 s after a local save,
a pull runs every 5 s; both merge through the same omacatch.sync.merge_into
the offline bundle engine uses, so conflict copies and the no-dropped-
keystroke guarantee are identical. When the service is unreachable the local
store is untouched and the failure is reported, never raised into the GUI.

Config (XDG): ~/.config/omacatch/config.json
  {"sync": {"url": "http://comms-broker:8791", "token_file": "~/.config/omacatch/sync-token"}}
The token file is read per request (never cached, never logged).
"""

from __future__ import annotations

import os
import json
import urllib.error
import urllib.request

from . import sync as syncmod
from .store import Store


class SyncOffline(Exception):
    """The sync service is unreachable; the local store is unaffected."""


def _load_token(path: str) -> str:
    path = os.path.expandvars(os.path.expanduser(path))
    with open(path) as f:
        return f.readline().strip()


def _request(url: str, token: str, body: dict | None = None,
             if_none_match: str | None = None, timeout: float = 10.0):
    headers = {"Authorization": "Bearer " + token,
               "Content-Type": "application/json"}
    if if_none_match:
        headers["If-None-Match"] = if_none_match
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"null"), dict(r.headers)
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
        raise SyncOffline(str(e)) from e


def _server_counts(headers: dict) -> dict:
    return {"created": int(headers.get("X-Merge-Created", 0)),
            "updated": int(headers.get("X-Merge-Updated", 0)),
            "conflicted": int(headers.get("X-Merge-Conflicted", 0))}


def get_bundle(cfg: dict) -> dict:
    """Pure HTTP GET: the current service bundle. Never touches a Store, so
    it is safe from any thread (the caller merges on its own thread)."""
    url = cfg["url"].rstrip("/") + "/v1/sync"
    token = _load_token(cfg["token_file"])
    status, bundle, _headers = _request(url, token)
    if status != 200 or not bundle:
        raise SyncOffline(f"unexpected GET status {status}")
    return bundle


def post_bundle(cfg: dict, bundle: dict) -> dict:
    """Pure HTTP POST: upload one bundle, return the merged one. Never
    touches a Store."""
    url = cfg["url"].rstrip("/") + "/v1/sync"
    token = _load_token(cfg["token_file"])
    status, merged, _headers = _request(url, token, body=bundle)
    if status != 200 or not merged:
        raise SyncOffline(f"unexpected POST status {status}")
    return merged


def pull_once(store: Store, cfg: dict) -> dict:
    """GET the service bundle and merge it into the local store."""
    url = cfg["url"].rstrip("/") + "/v1/sync"
    token = _load_token(cfg["token_file"])
    status, bundle, _headers = _request(url, token)
    if status != 200 or not bundle:
        raise SyncOffline(f"unexpected GET status {status}")
    summary = syncmod.merge_into(store, bundle)
    return {"summary": summary, "revision": bundle.get("revision")}


def push_once(store: Store, cfg: dict) -> dict:
    """POST the local bundle; the merged answer is merged back into the
    local store, so server-side conflict copies arrive here too. The result
    carries the server's own merge counts (X-Merge-*)."""
    url = cfg["url"].rstrip("/") + "/v1/sync"
    token = _load_token(cfg["token_file"])
    status, bundle, headers = _request(url, token, body=store.export_bundle())
    if status != 200 or not bundle:
        raise SyncOffline(f"unexpected POST status {status}")
    summary = syncmod.merge_into(store, bundle)
    return {"summary": summary, "revision": bundle.get("revision"),
            "server": _server_counts(headers)}


def sync_once(store: Store, cfg: dict) -> dict:
    """One full cycle: push local, then pull-merge the authoritative answer.
    Offline raises SyncOffline; the caller keeps the local store as is."""
    pushed = push_once(store, cfg)
    pulled = pull_once(store, cfg)
    return {"push": pushed, "pull": pulled}
