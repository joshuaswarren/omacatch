"""The sync service: auth, merge semantics, revision/ETag, restart safety.

Runs the real ThreadingHTTPServer in-process on an ephemeral port and speaks
plain HTTP to it — the same bytes the desktop client and the phone send.
"""

import json
import os
import threading
import urllib.error
import urllib.request

import pytest

from sync_server_loader import load_server_module

servermod = load_server_module()
make_server = servermod.make_server


@pytest.fixture()
def service(tmp_path, monkeypatch):
    token_file = tmp_path / "sync-token"
    token_file.write_text("s3cret-token\n")
    state = tmp_path / "sync-state.json"
    server = make_server(str(state), str(token_file), "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    info = {"base": f"http://127.0.0.1:{server.server_address[1]}/v1/sync",
            "token": "s3cret-token", "state": str(state)}
    yield info
    server.shutdown()
    server.server_close()


def _get(info, token=None, headers=None):
    h = {"Authorization": "Bearer " + (token or info["token"])}
    h.update(headers or {})
    req = urllib.request.Request(info["base"], headers=h)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read()), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, None, dict(e.headers)


def _post(info, body, token=None):
    h = {"Authorization": "Bearer " + (token or info["token"]),
         "Content-Type": "application/json"}
    req = urllib.request.Request(info["base"], data=json.dumps(body).encode(),
                                 headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read()), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, None, dict(e.headers)


def bundle(*notes, **extra):
    out = {"format": "omacatch-sync/1", "notes": [
        {"id": nid, "content": content, "modified": mod, "folder": 0}
        for nid, content, mod in notes]}
    out.update(extra)
    return out


def test_requires_bearer_token(service):
    status, _, _ = _get(service, token="wrong")
    assert status == 401
    req = urllib.request.Request(service["base"])
    try:
        urllib.request.urlopen(req, timeout=10)
        raise AssertionError("unauthenticated GET must fail")
    except urllib.error.HTTPError as e:
        assert e.code == 401
    status, _, _ = _post(service, bundle(("n1", "x", 1)), token="nope")
    assert status == 401


def test_get_returns_bundle_with_revision_and_etag(service):
    status, body, headers = _get(service)
    assert status == 200
    assert body["format"] == "omacatch-sync/1"
    assert body["revision"] == 0
    assert headers["X-Revision"] == "0"
    assert headers["ETag"] == '"rev-0"'
    status, _, headers = _get(service, headers={"If-None-Match": headers["ETag"]})
    assert status == 304


def test_post_merges_and_bumps_revision(service):
    status, body, headers = _post(service, bundle(("n1", "alpha", 1.0)))
    assert status == 200
    assert body["revision"] == 1
    assert headers["X-Revision"] == "1"
    ids = {n["id"]: n["content"] for n in body["notes"]}
    assert ids["n1"] == "alpha"
    status, body, headers = _post(service, bundle(("n2", "beta", 2.0)))
    assert body["revision"] == 2
    assert {n["id"] for n in body["notes"]} == {"n1", "n2"}


def test_post_divergent_edit_conflict_copy_keeps_both(service):
    _post(service, bundle(("n1", "original", 1.0)))
    # a client that edited the same note older than the stored one: its
    # content must survive as a conflict copy, the stored content stays
    status, body, headers = _post(service, bundle(("n1", "older edit", 0.5)))
    assert status == 200
    assert headers["X-Merge-Conflicted"] == "1"
    contents = {n["id"]: n["content"] for n in body["notes"]}
    assert contents["n1"] == "original"
    copies = [c for c in contents.values() if "conflict" in c.splitlines()[0]]
    assert len(copies) == 1 and copies[0].endswith("older edit")
    # a newer client edit wins and bumps the note in place
    status, body, _ = _post(service, bundle(("n1", "newer edit", 5.0)))
    ids = {n["id"]: n["content"] for n in body["notes"]}
    assert ids["n1"] == "newer edit"


def test_state_survives_restart(service, tmp_path):
    _post(service, bundle(("n1", "persist me", 1.0)))
    state = service["state"]
    token_file = tmp_path / "tok"
    token_file.write_text("s3cret-token\n")
    server2 = make_server(state, str(token_file), "127.0.0.1", 0)
    t = threading.Thread(target=server2.serve_forever, daemon=True)
    t.start()
    base2 = f"http://127.0.0.1:{server2.server_address[1]}/v1/sync"
    try:
        req = urllib.request.Request(base2, headers={
            "Authorization": "Bearer s3cret-token"})
        with urllib.request.urlopen(req, timeout=10) as r:
            body = json.loads(r.read())
        assert body["revision"] == 1
        assert body["notes"][0]["content"] == "persist me"
    finally:
        server2.shutdown()
        server2.server_close()


def test_bad_body_400(service):
    h = {"Authorization": "Bearer " + service["token"],
         "Content-Type": "application/json"}
    req = urllib.request.Request(service["base"], data=b"not json",
                                 headers=h, method="POST")
    try:
        urllib.request.urlopen(req, timeout=10)
        raise AssertionError("bad JSON must fail")
    except urllib.error.HTTPError as e:
        assert e.code == 400
    bad_format = {"format": "other/1", "notes": []}
    status, _, _ = _post(service, bad_format)
    assert status == 400


def test_malformed_collection_elements_400(service):
    """note_tags: ['x'] and friends answer 400 instead of crashing the
    merge with an AttributeError."""
    for body in (
        {"format": "omacatch-sync/1", "notes": [], "note_tags": ["x"]},
        {"format": "omacatch-sync/1", "notes": [], "note_tags": [{"note_id": 1}]},
        {"format": "omacatch-sync/1", "notes": [], "workspaces": [7]},
        {"format": "omacatch-sync/1", "notes": [], "workspaces": [{"spec": 3}]},
        {"format": "omacatch-sync/1", "notes": [], "tags": [{"id": "t"}]},
    ):
        status, _, _ = _post(service, body)
        assert status == 400, body


def test_merge_is_symmetric(tmp_path):
    merge_bundles = servermod.merge_bundles

    base = bundle(("n1", "same", 1.0))
    inc = bundle(("n1", "changed", 2.0))
    ab, _ = merge_bundles(base, inc)
    ba, _ = merge_bundles(inc, base)
    # the surviving primary note is deterministic; conflict-copy uuids are
    # random, so symmetry holds over the content multiset
    assert sorted(n["content"] for n in ab["notes"]) == \
        sorted(n["content"] for n in ba["notes"])


def test_an_edit_of_the_stored_version_is_a_fast_forward_not_a_conflict():
    """A client that sends `base` = the modified it last synced, and edited that
    version, replaces it cleanly. Before `base`, every push of an edited note
    left a conflict copy of the user's own previous text on the service."""
    merge_bundles = servermod.merge_bundles

    stored = bundle(("a", "typed", 100.0))
    pushed = bundle(("a", "typed more", 101.0))
    pushed["notes"][0]["base"] = 100.0
    merged, summary = merge_bundles(stored, pushed)
    assert summary == {"created": 0, "updated": 1, "conflicted": 0}
    assert [n["content"] for n in merged["notes"]] == ["typed more"]
    assert "base" not in merged["notes"][0]


def test_without_base_or_from_an_older_base_both_edits_survive():
    merge_bundles = servermod.merge_bundles

    stored = bundle(("a", "edited elsewhere", 105.0))
    for base in (None, 100.0):
        pushed = bundle(("a", "edited here", 106.0))
        if base is not None:
            pushed["notes"][0]["base"] = base
        merged, summary = merge_bundles(stored, pushed)
        assert summary["conflicted"] == 1, base
        assert sorted(n["content"].split(" (conflict")[0] for n in merged["notes"]) == \
            ["edited elsewhere", "edited here"]


def test_a_non_numeric_base_is_refused(service):
    body = bundle(("a", "x", 1.0))
    body["notes"][0]["base"] = "yesterday"
    status, _, _ = _post(service, body)
    assert status == 400


def test_a_fast_forward_never_moves_the_stored_version_back():
    """Codex/lab-w98 on #7: a client whose clock trails must not lower the
    stored `modified`, or the next concurrent edit would also pass as a
    fast-forward and silently replace the first edit."""
    merge_bundles = servermod.merge_bundles

    stored = bundle(("a", "original", 100.0))
    slow = bundle(("a", "edit from a slow clock", 90.0))
    slow["notes"][0]["base"] = 100.0
    after_slow, summary = merge_bundles(stored, slow)
    assert summary["conflicted"] == 1, "a non-advancing edit keeps both texts"
    primary = next(n for n in after_slow["notes"] if n["id"] == "a")
    assert primary["modified"] == 100.0

    other = bundle(("a", "concurrent edit", 110.0))
    other["notes"][0]["base"] = 100.0
    final, _ = merge_bundles(after_slow, other)
    texts = sorted(n["content"] for n in final["notes"])
    assert any(t.endswith("edit from a slow clock") for t in texts), texts
    assert "concurrent edit" in texts
    assert all(n["modified"] >= 100.0 for n in final["notes"] if n["id"] == "a")
