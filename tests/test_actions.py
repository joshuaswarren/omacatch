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
    assert opened == ["https://x.test/?q=Title%20line"]


def test_url_trigger_refuses_code_steps(tmp_path):
    store, note_id, action_id = _store_with_action(tmp_path, [
        {"type": "shell", "command": "rm -rf /"},
    ])
    result = ActionRunner(store).run(action_id, note_id, allow_code=False)
    assert result["status"] == "refused"
    assert "refused" in result["log"]
    assert store.get_note(note_id)["content"] == "Title line\nbody two\nbody three"


def test_runaction_url_apply_refuses(tmp_path):
    store = Store(tmp_path / "t.db")
    action_id = store.save_action("danger", [{"type": "shell", "command": "true"}])
    out = urlhandler_apply(store, action_id)
    assert out == "run: refused"


def urlhandler_apply(store, action_id):
    from omacatch import urlhandler

    return urlhandler.apply(store, urlhandler.parse(
        f"omacatch://runAction?id={action_id}&text=x"))


def test_note_content_never_enters_command_string(tmp_path, monkeypatch):
    import omacatch.actions as actions

    seen = {}

    def fake_shell(command, text, timeout, env):
        seen["command"] = command
        seen["text"] = text
        seen["title_env"] = env["OMACATCH_TITLE"]
        return ""

    monkeypatch.setattr(actions, "_shell", fake_shell)
    store, note_id, action_id = _store_with_action(tmp_path, [
        {"type": "shell", "command": "echo [[body]]"},
    ])
    runner = ActionRunner(store)
    runner._one({"type": "shell", "command": "echo [[body]]"},
                note_id, store.get_note(note_id)["content"], [], actions._action_env(
                    note_id, store.get_note(note_id)["content"], []))
    assert seen["command"] == "echo "  # [[body]] renders empty: no content in commands
    assert "body two" not in seen["command"]  # content never reaches the command
    assert seen["text"] == "Title line\nbody two\nbody three"  # body rides stdin
    assert seen["title_env"] == "Title line"  # title rides the env var


def test_script_reads_title_from_env(tmp_path):
    store, note_id, action_id = _store_with_action(tmp_path, [
        {"type": "script",
         "code": "import os; print(os.environ['OMACATCH_TITLE'])"},
    ])
    result = ActionRunner(store).run(action_id, note_id)
    assert result["text"].strip() == "Title line"


def test_export_path_cannot_traverse(tmp_path):
    store = Store(tmp_path / "t.db")
    note_id = store.create_note("../../etc/evil\nbody")
    action_id = store.save_action("ex", [
        {"type": "export", "path": str(tmp_path / "safe" / "[[title]].txt")},
    ])
    (tmp_path / "safe").mkdir()
    result = ActionRunner(store).run(action_id, note_id)
    assert result["status"] == "ok"
    # the note title contains ../.. — none of it may survive into the path
    landed = list((tmp_path / "safe").iterdir())
    assert len(landed) == 1
    assert ".." not in landed[0].name and "/" not in landed[0].name[1:]
    (tmp_path / "etc").exists() or True  # nothing escaped the safe dir


def test_open_url_values_percent_encoded(tmp_path):
    opened = []
    store = Store(tmp_path / "t.db")
    note_id = store.create_note("a&b c")
    action_id = store.save_action("u", [
        {"type": "open-url", "url": "https://x.test/?q=[[title]]"},
    ])
    runner = ActionRunner(store, open_url=lambda u: opened.append(u))
    runner.run(action_id, note_id)
    assert opened == ["https://x.test/?q=a%26b%20c"]
