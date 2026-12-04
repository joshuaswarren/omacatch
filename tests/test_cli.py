import io
import os
import subprocess
import sys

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

    from omacatch.paths import db_path
    from omacatch.store import Store

    store = Store(db_path())
    store.create_note("untagged squirrel")
    store.close()
    assert cli.main(["list", "--tag", "work"]) == 0
    out = capsys.readouterr().out
    assert "foxes" in out and "squirrel" not in out


def test_url_create_end_to_end_direct(tmp_path, monkeypatch, capsys):
    """A bare omacatch:// URL must never hit argparse (SystemExit 2)."""
    monkeypatch.setenv("OMACATCH_STATE_DIR", str(tmp_path))
    rc = cli.main(["omacatch://create?text=hello%20from%20a%20link"])
    assert rc == 0
    assert "created" in capsys.readouterr().out

    from omacatch.paths import db_path
    from omacatch.store import Store

    store = Store(db_path())
    assert store.list_notes()[0]["content"] == "hello from a link"
    store.close()


def test_url_create_end_to_end_subprocess(tmp_path, monkeypatch):
    """The real binary path: omacatch omacatch://create?... exits 0, no arg error."""
    monkeypatch.setenv("OMACATCH_STATE_DIR", str(tmp_path))
    repo_src = os.path.join(os.path.dirname(__file__), "..", "src")
    env = {**os.environ, "OMACATCH_STATE_DIR": str(tmp_path),
           "PYTHONPATH": repo_src}
    proc = subprocess.run(
        [sys.executable, "-m", "omacatch.cli",
         "omacatch://create?text=subprocess%20note"],
        env=env, capture_output=True, text=True, timeout=60, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "created" in proc.stdout
