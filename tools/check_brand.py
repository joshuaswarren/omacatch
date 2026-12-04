#!/usr/bin/env python3
"""Brand-hygiene gate: this repo must never name the products it was inspired by.

The forbidden fragments live base64-encoded below, decoded at runtime, so this
script never contains the plaintext terms and can never trip on itself. Any
tracked file (or, with --message-file, a commit message) containing a fragment
case-insensitively fails the check.

Run locally:  python tools/check-brand.py
In a hook:    python tools/check-brand.py --message-file .git/COMMIT_EDITMSG
"""

from __future__ import annotations

import argparse
import base64
import subprocess
from pathlib import Path

FRAGMENTS_B64 = "ZHJhZnQKYWdpbGV0b3J0b2lzZQ=="

# Files allowed to contain fragments (none today; keep the list empty so the
# gate stays absolute).
ALLOWED: set[str] = set()


def fragments() -> list[str]:
    return base64.b64decode(FRAGMENTS_B64).decode().splitlines()


def tracked_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files"], check=True, capture_output=True, text=True
    ).stdout
    return [Path(line) for line in out.splitlines() if line]


def scan(paths: list[Path], frags: list[str]) -> list[str]:
    hits: list[str] = []
    for p in paths:
        if not p.is_file() or str(p) in ALLOWED:
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lowered = text.lower()
        for frag in frags:
            needle = frag.lower()
            idx = lowered.find(needle)
            if idx >= 0:
                line_no = lowered[:idx].count("\n") + 1
                hits.append(f"{p}:{line_no}: contains forbidden fragment")
    return hits


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--message-file", help="also scan one commit-message file")
    args = ap.parse_args()

    frags = fragments()
    hits = scan(tracked_files(), frags)
    if args.message_file:
        msg = Path(args.message_file).read_text(encoding="utf-8", errors="replace")
        low = msg.lower()
        for frag in frags:
            if frag.lower() in low:
                hits.append("commit message: contains forbidden fragment")
    if hits:
        print("brand check FAILED: the repo must never name its inspiration")
        for h in hits:
            print(f"  {h}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
