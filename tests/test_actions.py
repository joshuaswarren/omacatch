from omacatch.actions import ActionRunner
from omacatch.store import ARCHIVE, TRASH, Store


def _store_with_action(tmp_path, steps):
    store = Store(tmp_path / "t.db")
    note_id = store.create_note("Title line\nbody two\nbody three")
    action_id = store.save_action("demo", steps)
    return store, note_id, action_id


def test_shell_capture_pipeline(tmp_path):
    store, note_id, action_id = _store_with_action(tmp_path, [
        {"type": "shell", "command": "tr a-z A-Z", "capture": True},
        {"type": "export", "path": str(tmp_path / "out.txt")},
    ])
    result = ActionRunner(store).run(action_id, note_id)
    assert result["status"] == "ok"
    assert (tmp_path / "out.txt").read_text() == "TITLE LINE\nBODY TWO\nBODY THREE"
    run = store.runs()[0]
    assert run["status"] == "ok" and "export:" in run["log"]


def test_script_capture_and_tag_archive(tmp_path):
    store, note_id, action_id = _store_with_action(tmp_path, [
        {"type": "script", "code": "print('processed')"},
        {"type": "tag", "name": "done"},
        {"type": "archive"},
    ])
    result = ActionRunner(store).run(action_id, note_id)
    assert result["status"] == "ok"
    assert store.get_note(note_id)["folder"] == ARCHIVE
    assert store.note_tags(note_id) == ["done"]


def test_error_stops_pipeline_and_logs(tmp_path):
    store, note_id, action_id = _store_with_action(tmp_path, [
        {"type": "shell", "command": "exit 3"},
        {"type": "trash"},
    ])
    result = ActionRunner(store).run(action_id, note_id)
    assert result["status"] == "error"
    assert "exited 3" in result["log"]
    assert store.get_note(note_id)["folder"] != TRASH  # trash never ran


def test_timeout_caps(tmp_path):
    store, note_id, action_id = _store_with_action(tmp_path, [
        {"type": "shell", "command": "sleep 30", "timeout": 1},
    ])
    result = ActionRunner(store).run(action_id, note_id)
    assert result["status"] == "error"
    assert "timed out" in result["log"]


def test_clipboard_injectable_and_template(tmp_path):
    copied = []
    store, note_id, action_id = _store_with_action(tmp_path, [
        {"type": "clipboard", "text": "[[title]] [[date]]"},
    ])
    runner = ActionRunner(store, clipboard=lambda t: copied.append(t) or f"{len(t)} bytes")
    result = runner.run(action_id, note_id)
    assert result["status"] == "ok"
    assert copied and copied[0].startswith("Title line ")


def test_open_url_injectable(tmp_path):
    opened = []
    store, note_id, action_id = _store_with_action(tmp_path, [
        {"type": "open-url", "url": "https://x.test/?q=[[title]]"},
    ])
    runner = ActionRunner(store, open_url=lambda u: opened.append(u))
    result = runner.run(action_id, note_id)
    assert result["status"] == "ok"
    assert opened == ["https://x.test/?q=Title line"]
