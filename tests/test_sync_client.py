"""The desktop live-sync client against the real in-process service."""

import threading

import pytest

from omacatch import sync_client
from omacatch.store import Store
from sync_server_loader import load_server_module

make_server = load_server_module().make_server


@pytest.fixture()
def live(tmp_path):
    token_file = tmp_path / "sync-token"
    token_file.write_text("tok-123\n")
    server = make_server(str(tmp_path / "state.json"), str(token_file),
                         "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    cfg = {"url": f"http://127.0.0.1:{server.server_address[1]}",
           "token_file": str(token_file)}
    yield cfg
    server.shutdown()
    server.server_close()


def test_push_pull_roundtrip(tmp_path, live):
    store = Store(tmp_path / "local.db")
    store.create_note("local note")
    result = sync_client.sync_once(store, live)
    assert result["push"]["server"]["created"] == 1

    other = Store(tmp_path / "remote.db")
    pulled = sync_client.pull_once(other, live)
    assert pulled["summary"]["created"] == 1
    assert other.list_notes()[0]["content"] == "local note"


def test_conflict_copies_arrive_from_server(tmp_path, live):
    a = Store(tmp_path / "a.db")
    b = Store(tmp_path / "b.db")
    note_id = a.create_note("original")
    sync_client.push_once(a, live)          # the note exists server-side now
    sync_client.pull_once(b, live)          # b has a copy

    import time

    time.sleep(0.01)
    b.save_content(note_id, "newer from b")
    sync_client.push_once(b, live)          # server now holds the newer edit
    sync_client.push_once(a, live)          # a pushes its older content: server
    # keeps the newer edit and answers with a bundle carrying a's content as a
    # conflict copy; merging that answer gives a both sides, like the offline
    # engine
    sync_client.pull_once(a, live)
    contents = [n["content"] for n in a.list_notes(folder=None)]
    assert any("newer from b" == c for c in contents)
    assert any("conflict" in c.splitlines()[0] and c.endswith("original")
               for c in contents)


def test_offline_fallback_keeps_local_store_intact(tmp_path):
    store = Store(tmp_path / "local.db")
    note_id = store.create_note("typed offline")
    (tmp_path / "sync-token").write_text("tok-123\n")
    cfg = {"url": "http://127.0.0.1:1",  # nothing listens here
           "token_file": str(tmp_path / "sync-token")}
    with pytest.raises(sync_client.SyncOffline):
        sync_client.sync_once(store, cfg)
    assert store.get_note(note_id)["content"] == "typed offline"
    assert len(store.list_notes()) == 1


def test_store_conn_refuses_foreign_thread(tmp_path):
    """Why the scheduler exports on the main thread: the SQLite connection is
    created there and refuses use from any other."""
    import sqlite3
    import threading

    store = Store(tmp_path / "t.db")
    errors = []

    def touch():
        try:
            store.conn.execute("SELECT 1")
        except sqlite3.ProgrammingError as e:
            errors.append(e)

    t = threading.Thread(target=touch)
    t.start()
    t.join()
    assert errors and isinstance(errors[0], sqlite3.ProgrammingError)


def test_worker_thread_never_touches_store(tmp_path, live):
    """The scheduler's contract, proven: the worker thread runs pure HTTP
    (get_bundle/post_bundle) and the Store is only ever touched from the
    thread that created it."""
    import threading

    store = Store(tmp_path / "local.db")
    store.create_note("from main")
    main_tid = threading.get_ident()
    touched = []

    def wrap(name, fn):
        def instrumented(*a, **k):
            touched.append((name, threading.get_ident()))
            return fn(*a, **k)
        return instrumented

    for name in ("export_bundle", "get_note", "save_content", "list_notes"):
        setattr(store, name, wrap(name, getattr(store, name)))

    remote_seen = {}
    worker_tid = {}

    def worker():
        worker_tid["tid"] = threading.get_ident()
        remote_seen["get"] = sync_client.get_bundle(live)

    def worker2(bundle):
        worker_tid["tid"] = threading.get_ident()
        remote_seen["post"] = sync_client.post_bundle(live, bundle)

    worker_thread = threading.Thread(target=worker)
    worker_thread.start()
    worker_thread.join()

    bundle = store.export_bundle()  # exported on the MAIN thread
    worker_thread2 = threading.Thread(target=worker2, args=(bundle,))
    worker_thread2.start()
    worker_thread2.join()

    assert worker_tid["tid"] != main_tid
    assert remote_seen["get"]["revision"] >= 0
    assert remote_seen["post"]["revision"] >= 0
    # every recorded Store touch happened on the main thread
    assert touched and all(tid == main_tid for _, tid in touched)
    assert any(name == "export_bundle" for name, _ in touched)


def test_token_path_expands_user_and_vars(tmp_path, monkeypatch):
    import os

    monkeypatch.setenv("OMACATCH_TEST_TOKENS", str(tmp_path))
    token_file = tmp_path / "sync-token"
    token_file.write_text("tok-abc\n")
    assert sync_client._load_token(str(token_file)) == "tok-abc"
    assert sync_client._load_token("$OMACATCH_TEST_TOKENS/sync-token") == "tok-abc"
