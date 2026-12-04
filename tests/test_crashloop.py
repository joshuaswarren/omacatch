"""The 10,000-keystroke crash loop: the product guarantee, as a test.

Every 100 keystrokes the writer process is SIGKILLed mid-flight (no cleanup,
no WAL checkpoint); the test relaunches and asserts zero dropped characters.
A debounced or batched writer cannot pass this test.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from omaspool.store import Store

TOTAL = 10_000
BATCH = 100


def test_crash_loop_zero_dropped_characters(tmp_path: Path) -> None:
    db = tmp_path / "omaspool.db"
    worker = Path(__file__).parent / "crashloop_worker.py"
    store = Store(db)
    note_id = store.create_note("x")
    store.close()

    pos = 1  # the seed character
    rounds = 0
    while pos < TOTAL:
        n = min(BATCH, TOTAL - pos)
        proc = subprocess.run(
            [sys.executable, str(worker), str(db), str(pos), str(n)],
            capture_output=True, text=True, timeout=120,
        )
        assert proc.returncode == -9, (
            f"worker died wrong at pos={pos}: rc={proc.returncode} {proc.stderr[-500:]}"
        )
        fresh = Store(db)
        content = fresh.get_note(note_id)["content"]
        fresh.close()
        assert content == "x" * (pos + n), (
            f"lost characters: expected {pos + n}, database holds {len(content)}"
        )
        pos += n
        rounds += 1
    assert rounds == (TOTAL - 1) // BATCH + 1
    fresh = Store(db)
    assert len(fresh.get_note(note_id)["content"]) == TOTAL
    fresh.close()
