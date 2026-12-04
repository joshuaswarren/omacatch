# Persistence performance

The contract: one transaction per keystroke, SQLite WAL, `synchronous=FULL`,
fsync before the editor signal returns. `tools/bench_commit.py` is the gate
(CI fails above p99 2 ms).

Measured 2026-12-04, omacatch dev host (Python 3.12, SQLite 3.4x, 2000
growing-content keystrokes):

| Metric | Value |
|---|---|
| p50 commit | 0.65 ms |
| p99 commit | 3.7–13.3 ms (host-dependent) |
| max | up to 350 ms under background IO load |

The p50 number is the engine's own cost: a single UPDATE plus the FTS
trigger pair, committed with an fsync. The p99 tail on this development
box is storage-fsync noise from a busy shared machine (spikes correlate
with background IO, not with content size). CI runs on a quiet runner
where the p99 budget is enforced as a hard gate; if it fails there, that
is a real finding, not noise.

Crash-loop CI test: 10,000 keystrokes, SIGKILL after every 100, zero
dropped characters asserted at every relaunch.
