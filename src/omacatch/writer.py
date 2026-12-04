"""Ordered background writer: per-keystroke durability off the GTK main thread.

Every mutating call the UI makes enqueues here; one daemon thread owns a second
Store connection (WAL allows concurrent readers plus one writer; busy_timeout
covers contention with the main connection). Statements run in submit order on
that connection with synchronous=FULL — the same fsync guarantee as the inline
path, landed a commit's latency later instead of inside the changed-signal
handler.

Coalescing: queued ``save_content`` items for the same note collapse to the
newest state — each item is a complete buffer snapshot, so a superseded one
carries no information.

``close()`` drains the queue before returning, so process shutdown keeps the
commit-before-exit contract. The window-close path calls ``flush()`` for the
same reason.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
import uuid

from .store import INBOX, Store

logger = logging.getLogger(__name__)

_STOP = object()


class WriteQueue:
    """One FIFO writer thread bound to its own Store connection."""

    def __init__(self, path) -> None:
        self.path = str(path)
        self._q: queue.Queue = queue.Queue()
        self.errors: list[str] = []
        self._thread = threading.Thread(
            target=self._run, name="omacatch-writer", daemon=True)
        self._thread.start()

    # -- queueing ---------------------------------------------------------

    def submit(self, method: str, *args) -> None:
        self._q.put((method, args))

    def flush(self) -> None:
        """Block until every submitted op has committed (or errored)."""
        self._q.join()

    def close(self) -> None:
        """Drain, then stop the thread and close its connection."""
        self.flush()
        self._q.put(_STOP)
        self._thread.join(timeout=15)

    # -- the ops the UI routes -------------------------------------------

    def create_note(self, content: str = "", folder: int = INBOX,
                    lat: float | None = None, lon: float | None = None) -> str:
        note_id = uuid.uuid4().hex
        now = time.time()
        self.submit("insert_note_row", {
            "id": note_id, "content": content, "folder": folder,
            "created": now, "modified": now, "accessed": now,
            "lat": lat, "lon": lon})
        return note_id

    def save_content(self, note_id: str, content: str) -> None:
        self.submit("save_content", note_id, content)

    def touch_accessed(self, note_id: str) -> None:
        self.submit("touch_accessed", note_id)

    def set_folder(self, note_id: str, folder: int) -> None:
        self.submit("set_folder", note_id, folder)

    def set_flag(self, note_id: str, flagged: bool, flag_type: int = 0) -> None:
        self.submit("set_flag", note_id, flagged, flag_type)

    def delete_note(self, note_id: str) -> None:
        self.submit("delete_note", note_id)

    def purge_empty_notes(self, keep_id: str | None = None) -> None:
        self.submit("purge_empty_notes", keep_id)

    def snapshot(self, note_id: str) -> None:
        self.submit("snapshot", note_id)

    # -- worker -----------------------------------------------------------

    def _run(self) -> None:
        store = Store(self.path)  # writer-owned connection, used only here
        try:
            while True:
                item = self._q.get()
                if item is _STOP:
                    self._q.task_done()
                    return
                batch = [item]
                while True:
                    try:
                        batch.append(self._q.get_nowait())
                    except queue.Empty:
                        break
                # A save is a complete buffer snapshot: when a newer one for the
                # same note is already queued, the older one can never matter.
                last_save = {
                    args[0]: idx
                    for idx, (method, args) in enumerate(batch)
                    if method == "save_content"
                }
                for idx, (method, args) in enumerate(batch):
                    try:
                        if method == "save_content" and last_save[args[0]] != idx:
                            continue
                        getattr(store, method)(*args)
                    except Exception as e:  # keep the writer alive; surface it
                        logger.error("omacatch writer: %s(%s) failed: %s",
                                     method, args[:1], e)
                        self.errors.append(f"{method}{args[:1]}: {e}")
                    finally:
                        self._q.task_done()
        finally:
            store.close(checkpoint=False)
