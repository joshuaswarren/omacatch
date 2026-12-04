"""SyncScheduler retry semantics: dirty edits are never dropped.

Uses a fake GLib that records scheduled callbacks and runs them inline, so
the whole state machine is headless. The worker thread performs ONLY pure
HTTP (sync_client.get_bundle/post_bundle take cfg, never a Store) and the
merge runs on the caller's thread via the fake idle queue.
"""

import threading

import pytest

from omacatch import sync_client
from omacatch.store import Store
from omacatch.sync_scheduler import SyncScheduler
from sync_server_loader import load_server_module

make_server = load_server_module().make_server


class FakeGLib:
    """Records timeouts/idle callbacks; tests fire them in order."""

    def __init__(self):
        self.timeouts = []  # (id, ms, fn)
        self.idle = []      # (id, fn)
        self._next = 1
        self.lock = threading.Lock()

    def timeout_add(self, ms, fn):
        with self.lock:
            sid = self._next
            self._next += 1
            self.timeouts.append((sid, ms, fn))
        return sid

    def source_remove(self, sid):
        self.timeouts = [t for t in self.timeouts if t[0] != sid]

    def idle_add(self, fn, *args):
        with self.lock:
            iid = self._next
            self._next += 1
            self.idle.append((iid, fn, args))
        return iid

    def run_idle(self):
        pending, self.idle = self.idle, []
        for _iid, fn, args in pending:
            fn(*args)

    def pop_timeout(self):
        return self.timeouts.pop(0) if self.timeouts else None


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


def _join_worker(sched):
    worker = sched._worker
    if worker is not None:
        worker.join(timeout=10)


def test_failed_push_is_retried_not_dropped(tmp_path, live):
    store = Store(tmp_path / "local.db")
    store.create_note("unsaved edit")
    states = []
    offline_cfg = {"url": "http://127.0.0.1:1", "token_file": live["token_file"]}
    glib = FakeGLib()
    sched = SyncScheduler(store, offline_cfg, states.append, glib=glib,
                          push_debounce_ms=5, pull_interval_ms=10 ** 6)

    sched.note_saved()
    assert sched._dirty is True
    sid, ms, fn = next(t for t in glib.timeouts if t[1] == 5)
    glib.source_remove(sid)
    fn()                     # debounce fires: worker starts, will fail
    _join_worker(sched)
    glib.run_idle()          # the failure lands on the main loop
    assert states[-1] == "cannot reach sync service"
    assert sched._dirty is True          # the edit is still pending
    # a retry push was re-armed (the pull interval also stays scheduled)
    assert any(ms == 5 for _sid, ms, _fn in glib.timeouts)
    sched.stop()


def test_successful_push_clears_dirty(tmp_path, live):
    store = Store(tmp_path / "local.db")
    store.create_note("will upload")
    states = []
    glib = FakeGLib()
    sched = SyncScheduler(store, live, states.append, glib=glib,
                          push_debounce_ms=5, pull_interval_ms=10 ** 6)

    sched.note_saved()
    _sid, _ms, fn = next(t for t in glib.timeouts if t[1] == 5)
    glib.source_remove(_sid)
    fn()
    _join_worker(sched)
    glib.run_idle()
    assert sched._dirty is False
    assert states[-1] == "synced"
    sched.stop()


def test_debounce_firing_in_flight_re_arms(tmp_path, live):
    store = Store(tmp_path / "local.db")
    store.create_note("edit one")
    states = []
    glib = FakeGLib()
    sched = SyncScheduler(store, live, states.append, glib=glib,
                          push_debounce_ms=5, pull_interval_ms=10 ** 6)

    sched.note_saved()
    _sid, _ms, fn = next(t for t in glib.timeouts if t[1] == 5)
    glib.source_remove(_sid)

    # simulate an in-flight worker before the debounce fires
    class FakeWorker:
        def is_alive(self):
            return True

    sched._worker = FakeWorker()
    fn()                     # fires while "in flight"
    assert glib.timeouts and glib.timeouts[-1][1] == 5  # re-armed, not dropped
    assert sched._dirty is True
    sched._worker = None
    sched.stop()


def test_pull_cycle_flushes_pending_edits(tmp_path, live):
    store = Store(tmp_path / "local.db")
    store.create_note("pending")
    states = []
    glib = FakeGLib()
    sched = SyncScheduler(store, live, states.append, glib=glib,
                          push_debounce_ms=5, pull_interval_ms=10 ** 6)

    sched.note_saved()
    glib.timeouts.clear()    # drop the debounce; simulate the pull cycle
    sched._pull_tick()       # dirty: the cycle must push first
    _join_worker(sched)
    glib.run_idle()
    assert sched._dirty is False
    sched.stop()


def test_merge_is_deferred_to_the_main_loop(tmp_path, live):
    """The worker queues the merge as an idle callback; it never merges
    inside its own thread (where the Store would be foreign)."""
    store = Store(tmp_path / "local.db")
    store.create_note("merge side")
    glib = FakeGLib()
    sched = SyncScheduler(store, live, lambda _state: None, glib=glib,
                          push_debounce_ms=5, pull_interval_ms=10 ** 6)
    sched.note_saved()
    _sid, _ms, fn = next(t for t in glib.timeouts if t[1] == 5)
    glib.source_remove(_sid)
    fn()
    worker = sched._worker
    worker.join(timeout=10)
    assert glib.idle, "merge must be deferred to the main loop"
    glib.run_idle()
    sched.stop()


def test_stop_cancels_timers_and_ignores_ticks(tmp_path, live):
    store = Store(tmp_path / "local.db")
    glib = FakeGLib()
    sched = SyncScheduler(store, live, lambda _s: None, glib=glib,
                          push_debounce_ms=5, pull_interval_ms=10 ** 6)
    assert len(glib.timeouts) == 1  # the pull tick
    sched.note_saved()
    assert len(glib.timeouts) == 2  # the armed push debounce
    sched.stop()
    assert glib.timeouts == []      # both cancelled
    assert sched._dirty is False
    assert sched._pull_tick() is False  # ticks are ignored after stop
