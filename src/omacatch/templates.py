"""Template interpolation for action steps.

Supported tags: [[title]] (first line), [[body]] (full content), [[line|N]]
(1-based Nth line, empty string when absent), [[date]] (local YYYY-MM-DD),
[[tags]] (comma-separated tag names). Unknown tags pass through unchanged so
a typo is visible in the output instead of silently empty.
"""

from __future__ import annotations

import datetime
import re

TAG = re.compile(r"\[\[(title|body|line\|\d+|date|tags)\]\]")


def note_title(content: str) -> str:
    lines = content.strip().splitlines()
    return lines[0].strip() if lines else ""


def render(template: str, content: str, tags: list[str] | None = None,
           now: datetime.datetime | None = None) -> str:
    now = now or datetime.datetime.now()

    def sub(m: re.Match) -> str:
        tag = m.group(1)
        if tag == "title":
            return note_title(content)
        if tag == "body":
            return content
        if tag.startswith("line|"):
            n = int(tag.split("|", 1)[1])
            lines = content.splitlines()
            return lines[n - 1].strip() if 0 < n <= len(lines) else ""
        if tag == "date":
            return now.strftime("%Y-%m-%d")
        if tag == "tags":
            return ",".join(tags or [])
        return m.group(0)  # unreachable; TAG only matches known tags

    return TAG.sub(sub, template)
