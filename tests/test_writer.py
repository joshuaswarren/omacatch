"""Background writer: ordering, coalescing, durability, and the async routes."""

import sqlite3
import time

from omacatch.store import INBOX, Store
from omacatch.writer import WriteQueue


def test_queue_commits_in_order(tmp_path):
    store = Store(tmp_path / "t.db")
    writer = store.attach_writer()
    note_id = writer.create_note()
    writer.save_content(note_id, "hello")
    writer.flush()
    assert store.get_note(note_id)["content"] == "hello"
    store.close()


def test_save_coalesces_to_latest_snapshot(tmp_path):
    store = Store(tmp_path / "t.db")
    writer = store.attach_writer()
    note_id = writer.create_note()
    for i in range(200):
        writer.save_content(note_id, f"state-{i}")
    writer.flush()
    assert store.get_note(note_id)["content"] == "state-199"
    store.close()


def test_store_close_drains_the_writer(tmp_path):
    path = tmp_path / "t.db"
    store = Store(path)
    writer = store.attach_writer()
    note_id = writer.create_note()
    for i in range(50):
        writer.save_content(note_id, str(i))
    store.close()  # drains + stops the writer before checkpointing
    conn = sqlite3.connect(path)
    try:
        assert conn.execute(
            "SELECT content FROM notes").fetchone()[0] == "49"
    finally:
        conn.close()


def test_create_then_purge_orders_correctly(tmp_path):
    store = Store(tmp_path / "t.db")
    writer = store.attach_writer()
    a = writer.create_note()
    keep = writer.create_note()
    writer.purge_empty_notes(keep_id=keep)
    writer.flush()
    assert store.get_note(a) is None
    assert store.get_note(keep) is not None
    store.close()


def test_touch_flag_and_snapshot(tmp_path):
    store = Store(tmp_path / "t.db")
    writer = store.attach_writer()
    note_id = writer.create_note("content")
    writer.touch_accessed(note_id)
    writer.set_flag(note_id, True)
    writer.save_content(note_id, "edited")
    writer.snapshot(note_id)
    writer.flush()
    note = store.get_note(note_id)
    assert note["flagged"] == 1
    assert note["content"] == "edited"
    store.close()


def test_writer_survives_a_failed_op(tmp_path):
    store = Store(tmp_path / "t.db")
    writer = store.attach_writer()
    writer.save_content("no-such-note", "x")  # updates zero rows, commits fine
    writer.submit("set_accessed", "gone", "not-a-float")  # may raise inside
    note_id = writer.create_note("after")
    writer.flush()
    assert store.get_note(note_id) is not None
    store.close()


def test_async_routes_fallback_without_writer(tmp_path):
    store = Store(tmp_path / "t.db")  # no writer attached: sync behavior
    note_id = store.create_note_async()
    store.save_content_async(note_id, "typed")
    store.touch_accessed_async(note_id)
    store.set_folder_async(note_id, INBOX)
    store.purge_empty_notes_async(keep_id=note_id)
    store.snapshot_async(note_id)
    assert store.get_note(note_id)["content"] == "typed"
    store.close()


def test_async_create_returns_usable_id(tmp_path):
    store = Store(tmp_path / "t.db")
    store.attach_writer()
    note_id = store.create_note_async()
    store.save_content_async(note_id, "body")
    if store.writer is not None:
        store.writer.flush()
    assert store.get_note(note_id)["content"] == "body"
    store.close()


def test_latest_active_skips_untyped_rows(tmp_path):
    """An empty note can never be reopened — even while its queued purge is
    still in flight."""
    store = Store(tmp_path / "t.db")
    a = store.create_note("typed")
    time.sleep(0.01)
    store.create_note("")  # newer, but empty
    assert store.latest_active()["id"] == a
    store.close()


def test_purge_is_a_coalescing_barrier(tmp_path):
    """A save queued BEFORE a purge must commit first: coalescing it into a
    later save would let the purge delete a note whose text was in flight."""
    store = Store(tmp_path / "t.db")
    writer = store.attach_writer()
    note_id = writer.create_note()
    writer.save_content(note_id, "typed text")   # before the barrier
    writer.purge_empty_notes()                    # barrier
    writer.save_content(note_id, "typed more")   # after the barrier
    writer.flush()
    note = store.get_note(note_id)
    assert note is not None, "purge deleted a note with in-flight text"
    assert note["content"] == "typed more"
    store.close()


def test_pending_content_overlays_committed(tmp_path):
    store = Store(tmp_path / "t.db")
    writer = store.attach_writer()
    note_id = store.create_note("old")
    writer.save_content(note_id, "new uncommitted")
    # Until the writer lands it, the overlay serves the queued text.
    seen = store.pending_content(note_id)
    writer.flush()
    assert seen == "new uncommitted"
    assert store.pending_content(note_id) is None  # committed: overlay clears
    assert store.get_note(note_id)["content"] == "new uncommitted"
    store.close()


def test_latest_pending_tracks_newest_save(tmp_path):
    store = Store(tmp_path / "t.db")
    writer = store.attach_writer()
    a = store.create_note("a")
    b = store.create_note("b")
    writer.save_content(a, "x")
    writer.save_content(b, "y")
    assert store.latest_pending() == b
    writer.flush()
    assert store.latest_pending() is None
    store.close()


def test_barrier_then_saves_still_coalesce(tmp_path):
    """Saves after the barrier still collapse to the newest snapshot."""
    store = Store(tmp_path / "t.db")
    writer = store.attach_writer()
    note_id = writer.create_note()
    writer.save_content(note_id, "first")
    writer.purge_empty_notes()
    for i in range(20):
        writer.save_content(note_id, f"after-{i}")
    writer.flush()
    assert store.get_note(note_id)["content"] == "after-19"
    store.close()
