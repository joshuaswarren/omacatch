"""Empty-note cleanup and latest-active lookup."""

import time

from omacatch.store import Store


def test_purge_empty_notes_keeps_the_kept_and_typed(tmp_path):
    store = Store(tmp_path / "t.db")
    typed = store.create_note("real content")
    empty1 = store.create_note("")
    empty2 = store.create_note("   \n")
    keep_id = store.create_note("")  # a fresh note currently open
    removed = store.purge_empty_notes(keep_id=keep_id)
    assert removed == 2
    assert store.get_note(typed) is not None
    assert store.get_note(keep_id) is not None
    assert store.get_note(empty1) is None
    assert store.get_note(empty2) is None


def test_latest_active_orders_by_accessed(tmp_path):
    store = Store(tmp_path / "t.db")
    a = store.create_note("a")
    time.sleep(0.01)
    b = store.create_note("b")
    store.touch_accessed(a)
    assert store.latest_active()["id"] == a
    store.touch_accessed(b)
    assert store.latest_active()["id"] == b
    assert store.latest_active()["content"] == "b"


def test_save_content_refreshes_accessed(tmp_path):
    """Typing resets the New-Note-After idle timer: save_content updates
    'accessed', so the launch gate measures the last keystroke, not the
    last open."""
    store = Store(tmp_path / "t.db")
    note_id = store.create_note("start")
    before = store.get_note(note_id)["accessed"]
    time.sleep(0.02)
    store.save_content(note_id, "typed more")
    after = store.get_note(note_id)["accessed"]
    assert after > before
    assert store.latest_active()["id"] == note_id
