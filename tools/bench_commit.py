#!/usr/bin/env python3
"""Keystroke-path benchmark. Fails if p99 submit latency exceeds the budget.

The UI never commits inline anymore: save_content_async enqueues to the
WriteQueue, whose own connection runs the fsync on a daemon thread. What a
keystroke waits on is the enqueue — so that is the number this gates. It also
proves the durability contract end to end: every queued save must be visible
after the queue drains, and close() must have drained it.
"""

from __future__ import annotations

import os
import sqlite3
import statistics
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from omacatch.store import Store

BUDGET_MS = 1.0
KEYSTROKES = 2000


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "bench.db")
        store = Store(path)
        writer = store.attach_writer()
        note_id = writer.create_note()
        samples: list[float] = []
        text = "x"
        for i in range(KEYSTROKES):
            text += chr(97 + (i % 26))
            t0 = time.perf_counter()
            writer.save_content(note_id, text)
            samples.append((time.perf_counter() - t0) * 1000.0)
        t0 = time.perf_counter()
        store.close()  # drains the writer, then checkpoints
        drain_ms = (time.perf_counter() - t0) * 1000.0
        # Durability check on a fresh connection: every save committed.
        conn = sqlite3.connect(path)
        try:
            got = conn.execute(
                "SELECT content FROM notes WHERE id = ?",
                (note_id,)).fetchone()
        finally:
            conn.close()
    if got is None or got[0] != text:
        print("benchmark FAILED: queued saves did not all commit")
        return 1
    p50 = statistics.median(samples)
    p99 = sorted(samples)[int(len(samples) * 0.99) - 1]
    print(f"keystroke submit over {KEYSTROKES} keystrokes:"
          f" p50={p50:.3f}ms p99={p99:.3f}ms max={max(samples):.3f}ms"
          f" drain={drain_ms:.1f}ms (budget p99 < {BUDGET_MS}ms)")
    if p99 >= BUDGET_MS:
        print("benchmark FAILED: p99 submit latency above budget")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
