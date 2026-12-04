"""Sync engine: deterministic LWW, conflict copies, atomic bundles."""

import json

from omacatch import sync as syncmod
from omacatch.store import Store


def _two_stores(tmp_path):
    a = Store(tmp_path / "a.db")
    b = Store(tmp_path / "b.db")
    return a, b


def test_first_sync_creates_remote_notes(tmp_path):
    a, b = _two_stores(tmp_path)
    note_id = a.create_note("from a")
    b_mod = syncmod.merge_into(b, a.export_bundle())
    assert b_mod["created"] == 1
    assert b.get_note(note_id)["content"] == "from a"


def test_lww_newest_wins(tmp_path):
    a, b = _two_stores(tmp_path)
    note_id = a.create_note("original")
    # seed both sides with the same note via bundle
    syncmod.merge_into(b, a.export_bundle())
    # diverge: b edits newer
    import time

    time.sleep(0.01)
    b.save_content(note_id, "b wins (newer)")
    summary = syncmod.merge_into(a, b.export_bundle())
    assert summary["updated"] == 1
    assert a.get_note(note_id)["content"] == "b wins (newer)"


def test_conflict_copy_preserves_loser(tmp_path):
    a, b = _two_stores(tmp_path)
    note_id = a.create_note("original")
    syncmod.merge_into(b, a.export_bundle())
    import time

    time.sleep(0.01)
    b.save_content(note_id, "newer from b")
    syncmod.merge_into(a, b.export_bundle())
    # a's note now holds b's content; a's original must exist as a conflict copy
    assert a.get_note(note_id)["content"] == "newer from b"
    contents = [n["content"] for n in a.list_notes(folder=None)]
    assert any("original" in c and "conflict" in c.splitlines()[0] for c in contents)
    conflict = next(n for n in a.list_notes(folder=None)
                    if "conflict" in (n["content"].splitlines() or [""])[0])
    assert conflict["content"].endswith("original")


def test_merge_is_symmetric_and_deterministic(tmp_path):
    a, b = _two_stores(tmp_path)
    n1 = a.create_note("keep a")
    n2 = b.create_note("only b")
    import time

    time.sleep(0.01)
    syncmod.merge_into(b, a.export_bundle())
    syncmod.merge_into(a, b.export_bundle())
    a_content = sorted(n["content"] for n in a.list_notes(folder=None))
    b_content = sorted(n["content"] for n in b.list_notes(folder=None))
    assert a_content == b_content
    assert "keep a" in a_content and "only b" in a_content
    assert {n["id"] for n in a.list_notes(folder=None)} >= {n1, n2}


def test_tags_and_workspaces_merge_additively(tmp_path):
    a, b = _two_stores(tmp_path)
    note_a = a.create_note("a")
    a.add_tag(note_a, "work")
    a.save_workspace("daily", {"tags": ["work"]})
    syncmod.merge_into(b, a.export_bundle())
    assert b.workspace("daily") is not None
    assert b.all_tags()[0]["name"] == "work"
    # union: b's own tag survives
    note_b = b.create_note("b")
    b.add_tag(note_b, "home")
    syncmod.merge_into(a, b.export_bundle())
    names = {t["name"] for t in a.all_tags()}
    assert {"work", "home"} <= names


def test_bundle_file_is_atomic_and_roundtrips(tmp_path):
    import os

    a = Store(tmp_path / "a.db")
    a.create_note("persist me")
    target = syncmod.export_bundle_file(a, str(tmp_path))
    assert os.path.exists(target)
    assert not os.path.exists(target + ".tmp")
    with open(target) as f:
        data = json.load(f)
    assert data["format"] == "omacatch-sync/1"
    b = Store(tmp_path / "b.db")
    remote = syncmod.load_bundle_file(str(tmp_path))
    assert remote is not None
    syncmod.merge_into(b, remote)
    assert b.list_notes()[0]["content"] == "persist me"


def test_merge_is_atomic_on_mid_merge_crash(tmp_path):
    """A crash mid-merge must roll back everything: no partial notes, no
    half-applied watermarks."""
    a, b = _two_stores(tmp_path)
    note_id = a.create_note("seed")
    syncmod.merge_into(b, a.export_bundle())

    remote = b.export_bundle()
    remote["notes"].append({
        "id": "cafebad", "content": "new remote note", "flagged": 0,
        "flag_type": 0, "folder": 0, "created": 1.0,
        "modified": 2.0, "accessed": 2.0, "lat": None, "lon": None,
    })
    # sabotage the tag phase so the merge dies after the notes phase applied
    def exploding_import_tag(name):
        raise RuntimeError("crash mid-merge")

    remote["tags"] = [{"id": "t", "name": "sabotage"}]
    real_import_tag = a.import_tag
    a.import_tag = exploding_import_tag  # type: ignore[method-assign]
    try:
        try:
            syncmod.merge_into(a, remote)
        except RuntimeError:
            pass
        else:
            raise AssertionError("merge should have raised")
    finally:
        a.import_tag = real_import_tag  # type: ignore[method-assign]

    # rollback guarantees: the divergent-conflict machinery never ran, the
    # new remote note is absent, watermarks untouched
    assert a.get_note("cafebad") is None
    assert a.watermark("cafebad") is None
    assert a.get_note(note_id)["content"] == "seed"
    assert a.all_tags() == []  # the sabotaged tag insert rolled back too
    # and the store still works: a clean merge succeeds afterwards
    b.create_note("post-crash note")
    summary = syncmod.merge_into(a, b.export_bundle())
    assert summary["created"] >= 1
    assert any(n["content"] == "post-crash note" for n in a.list_notes(folder=None))
