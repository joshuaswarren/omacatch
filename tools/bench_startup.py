#!/usr/bin/env python3
"""Cold-start budget for the capture launcher: store open + first-note create
must stay under 100 ms on the runner's disk. The GTK window paint is not
measurable headless; everything on the critical path before it is."""

from __future__ import annotations

import os
import statistics
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from omacatch.store import Store

BUDGET_MS = 100.0
RUNS = 5


def one_run(tmp: str, i: int) -> float:
    t0 = time.perf_counter()
    store = Store(os.path.join(tmp, f"start{i}.db"))
    store.create_note("")  # capture creates its note on the first keystroke
    store.close()
    return (time.perf_counter() - t0) * 1000.0


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        samples = [one_run(tmp, i) for i in range(RUNS)]
    med = statistics.median(samples)
    worst = max(samples)
    print(f"capture cold path (open+create+close): median={med:.1f}ms "
          f"worst={worst:.1f}ms (budget < {BUDGET_MS}ms)")
    if worst >= BUDGET_MS:
        print("startup benchmark FAILED")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
