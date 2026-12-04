"""Action bundles and the starter pack."""

import json

from omacatch import bundles
from omacatch.store import Store


def test_starter_pack_installs_and_is_idempotent(tmp_path):
    store = Store(tmp_path / "t.db")
    n1 = bundles.init_starter_pack(store)
    assert n1 == len(bundles.STARTER_PACK)
    # user edits one action, re-init: edit survives, nothing new added
    store.save_action("Copy", [{"type": "clipboard", "text": "edited"}])
    n2 = bundles.init_starter_pack(store)
    assert n2 == 0
    assert store.action("Copy")["steps"][0]["text"] == "edited"


def test_export_import_roundtrip(tmp_path):
    store = Store(tmp_path / "a.db")
    store.save_action("mine", [{"type": "clipboard", "text": "[[title]]"}])
    path = str(tmp_path / "bundle.json")
    n = bundles.export_bundles(store, path)
    assert n == 1

    other = Store(tmp_path / "b.db")
    imported = bundles.import_bundles(other, path)
    assert imported == 1
    assert other.action("mine")["steps"] == [{"type": "clipboard", "text": "[[title]]"}]
    data = json.loads(open(path).read())
    assert data["format"] == bundles.FORMAT


def test_starter_pack_steps_are_safe_by_construction():
    for action in bundles.STARTER_PACK:
        for step in action["steps"]:
            command = step.get("command", "") or step.get("code", "")
            # no content template may ever reach a shell or python command
            assert "[[body]]" not in command
            assert "[[line|" not in command
            assert "[[title]]" not in command
            if step.get("type") == "shell":
                # commands carry no templates at all, or the safe [[date]]
                assert "[[" not in command or "[[date]]" in command
