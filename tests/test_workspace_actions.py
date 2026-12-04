from omacatch.store import ARCHIVE, INBOX, Store


def test_workspace_spec_folders_tags_any(tmp_path):
    store = Store(tmp_path / "t.db")
    a = store.create_note("a")
    b = store.create_note("b")
    c = store.create_note("c")
    store.set_folder(b, ARCHIVE)
    store.add_tag(a, "work")
    store.add_tag(b, "home")
    store.add_tag(c, "work")
    store.add_tag(c, "home")

    rows = store.list_notes(folders=[INBOX, ARCHIVE])
    assert {r["id"] for r in rows} == {a, b, c}
    rows = store.list_notes(folders=[INBOX], tags=["home"])
    assert {r["id"] for r in rows} == {c}
    rows = store.list_notes(tags=["work", "home"], tag_match="all")
    assert {r["id"] for r in rows} == {c}
    rows = store.list_notes(tags=["work"], tag_match="any")
    assert {r["id"] for r in rows} == {a, c}


def test_workspace_spec_flagged_and_order(tmp_path):
    store = Store(tmp_path / "t.db")
    a = store.create_note("first")
    b = store.create_note("second")
    store.set_flag(a, True, flag_type=1)
    rows = store.list_notes(flagged=True)
    assert [r["id"] for r in rows] == [a]
    rows = store.list_notes(folder=None, order="created ASC")
    assert [r["id"] for r in rows] == [a, b]


def test_action_crud_and_runs(tmp_path):
    store = Store(tmp_path / "t.db")
    action_id = store.save_action("demo", [{"type": "clipboard"}])
    again = store.save_action("demo", [{"type": "clipboard"}, {"type": "archive"}])
    assert again == action_id
    assert len(store.action(action_id)["steps"]) == 2
    assert store.action("demo")["id"] == action_id  # name lookup
    store.log_run(action_id, None, 1.0, 5, "ok", "log line")
    run = store.runs()[0]
    assert run["status"] == "ok" and run["duration_ms"] == 5
    store.delete_action(action_id)
    assert store.action(action_id) is None
