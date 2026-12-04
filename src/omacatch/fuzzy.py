"""Fuzzy matching for the quick-switcher.

score(query, candidate) returns None when the query is not a subsequence of
the candidate (case-insensitive); otherwise a higher-is-better float that
rewards contiguous runs and start-of-word hits. rank() sorts best first.
"""

from __future__ import annotations

import math


def score(query: str, candidate: str) -> float | None:
    q = query.lower()
    s = candidate.lower()
    if not q:
        return 0.0
    total = 0.0
    run = 0.0
    qi = 0
    prev_hit = -2
    for i, ch in enumerate(s):
        if qi < len(q) and ch == q[qi]:
            if i == prev_hit + 1:
                run += 1.0
            else:
                run = 1.0
            base = 1.0 + min(run, 8.0)  # contiguous runs compound, capped
            if i == 0 or s[i - 1] in " -_/.":
                base += 2.0  # start of word
            total += base
            prev_hit = i
            qi += 1
    if qi < len(q):
        return None
    # shorter candidates beat longer ones on equal matches
    return total - math.log(len(s) + 1) / 4


def rank(query: str, candidates: list[tuple[str, str]]) -> list[tuple[str, str, float]]:
    """Rank (key, label) pairs by fuzzy score; non-matches drop out."""
    scored = []
    for key, label in candidates:
        s = score(query, label) or score(query, key)
        if s is not None:
            scored.append((key, label, s))
    scored.sort(key=lambda t: -t[2])
    return scored
