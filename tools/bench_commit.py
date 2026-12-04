#!/usr/bin/env python3
"""Per-keystroke commit benchmark. Fails if p99 commit latency exceeds 2 ms.

Run in CI on the runner's disk. The budget comes from the product contract:
typing speed is bounded by human hands, so a commit that fsyncs in under 2 ms
is never the thing you wait for.
"""

from __future__ import annotations

import os
import statistics
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from omacatch.store import Store

BUDGET_MS = 2.0
KEYSTROKES = 2000


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(os.path.join(tmp, "bench.db"))
        note_id = store.create_note("x")
        samples: list[float] = []
        text = "x"
        for i in range(KEYSTROKES):
            text += chr(97 + (i % 26))
            t0 = time.perf_counter()
            store.save_content(note_id, text)
            samples.append((time.perf_counter() - t0) * 1000.0)
        store.close()
    p50 = statistics.median(samples)
    p99 = sorted(samples)[int(len(samples) * 0.99) - 1]
    print(f"per-keystroke commit over {KEYSTROKES} keystrokes:"
          f" p50={p50:.3f}ms p99={p99:.3f}ms max={max(samples):.3f}ms"
          f" (budget p99 < {BUDGET_MS}ms)")
    if p99 >= BUDGET_MS:
        print("benchmark FAILED: p99 commit latency above budget")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
