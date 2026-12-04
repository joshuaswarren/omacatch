import io

from omacatch import cli


def test_add_list_search(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OMACATCH_STATE_DIR", str(tmp_path))
    monkeypatch.setattr("sys.stdin", io.StringIO("a note about foxes\n"))
    assert cli.main(["add", "-", "--tags", "work"]) == 0

    assert cli.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "a note about foxes" in out

    assert cli.main(["search", "fox"]) == 0
    assert "a note about foxes" in capsys.readouterr().out

    assert cli.main(["search", "zzz"]) == 0
    assert capsys.readouterr().out == ""

    # the tag path: list only notes with the tag
    from omacatch.paths import db_path
    from omacatch.store import Store

    store = Store(db_path())
    store.create_note("untagged squirrel")
    store.close()
    assert cli.main(["list", "--tag", "work"]) == 0
    out = capsys.readouterr().out
    assert "foxes" in out and "squirrel" not in out
