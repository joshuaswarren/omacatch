"""Launch-to-type: reuse-or-fresh decision and empty-note hygiene.

The contract (parity with the reference capture flow):
- On launch or re-activation, if the last active note was touched within the
  configured timeout, it is reopened (cursor at end); otherwise a fresh
  blank note is created.
- A note the user never typed into is cleaned up on switch/close/timeout so
  the list never fills with empties.

Pure functions, headless-testable. `timeout=None` means "Never" (always
reuse the last active note); 0 means every activation is a fresh note.
"""

from __future__ import annotations

TIMEOUT_CHOICES: tuple[tuple[str, int | None], ...] = (
    ("0s", 0), ("30s", 30), ("60s", 60), ("5m", 300),
    ("15m", 900), ("1h", 3600), ("Never", None),
)
DEFAULT_TIMEOUT = 60


def timeout_from_config(value) -> int | None:
    """Accept the stored number (seconds) or None; anything else -> default."""
    if value is None:
        return DEFAULT_TIMEOUT
    if isinstance(value, bool):
        return DEFAULT_TIMEOUT
    if value == -1 or value == "never":
        return None
    if isinstance(value, (int, float)):
        return max(0, int(value))
    return DEFAULT_TIMEOUT


def should_reuse(timeout: int | None, age_seconds: float | None) -> bool:
    """True when the last active note should be reopened. `age_seconds` is
    the time since it was last touched (None = there is no note). A timeout
    of 0 means every activation creates a fresh note."""
    if age_seconds is None:
        return False
    if timeout is None:
        return True
    if timeout == 0:
        return False
    return age_seconds <= timeout


def is_untyped(content: str | None) -> bool:
    """A note that never received a keystroke: empty or whitespace only."""
    return not (content or "").strip()
