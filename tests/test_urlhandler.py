import pytest

from omacatch import urlhandler
from omacatch.store import Store


def test_parse_create_with_clipboard_token():
    parsed = urlhandler.parse(
        "omacatch://create?text=%7C%7Cclipboard%7C%7C%20tail",
        clipboard_reader=lambda: "CLIP")
    assert parsed["verb"] == "create"
    assert parsed["text"] == "CLIP tail"


def test_parse_all_verbs():
    assert urlhandler.parse("omacatch://open")["verb"] == "open"
    assert urlhandler.parse("omacatch://search?query=fox")["params"]["query"] == "fox"
    assert urlhandler.parse("omacatch://append?id=abc&text=x%20y")["params"]["id"] == "abc"
    with pytest.raises(ValueError):
        urlhandler.parse("omacatch://bogus?x=1")
    with pytest.raises(ValueError):
        urlhandler.parse("omacatch://")


def test_apply_create_append_prepend(tmp_path):
    store = Store(tmp_path / "t.db")
    note_id = store.create_note("first")
    out = urlhandler.apply(store, urlhandler.parse(
        f"omacatch://append?id={note_id}&text=%2Bmore"))
    assert "appended" in out
    assert store.get_note(note_id)["content"] == "first+more"
    urlhandler.apply(store, urlhandler.parse(
        f"omacatch://prepend?id={note_id}&text=start-"))
    assert store.get_note(note_id)["content"].startswith("start-first")


def test_apply_runaction_creates_note_and_runs(tmp_path):
    store = Store(tmp_path / "t.db")
    action_id = store.save_action("safe", [{"type": "tag", "name": "from-link"}])
    out = urlhandler.apply(store, urlhandler.parse(
        f"omacatch://runAction?id={action_id}&text=new%20note"))
    assert out == "run: ok"
    rows = store.list_notes()
    assert rows[0]["content"] == "new note"
    assert store.note_tags(rows[0]["id"]) == ["from-link"]
    assert store.runs()[0]["status"] == "ok"
