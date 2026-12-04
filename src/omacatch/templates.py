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
           now: datetime.datetime | None = None,
           value_transform=None) -> str:
    """Interpolate a template. `value_transform` runs on every substituted
    value (used by render_path / render_url to keep content out of dangerous
    positions); it never touches the literal template text around tags."""
    now = now or datetime.datetime.now()

    def sub(m: re.Match) -> str:
        tag = m.group(1)
        if tag == "title":
            value = note_title(content)
        elif tag == "body":
            value = content
        elif tag.startswith("line|"):
            n = int(tag.split("|", 1)[1])
            lines = content.splitlines()
            value = lines[n - 1].strip() if 0 < n <= len(lines) else ""
        elif tag == "date":
            value = now.strftime("%Y-%m-%d")
        elif tag == "tags":
            value = ",".join(tags or [])
        else:
            return m.group(0)  # unreachable; TAG only matches known tags
        return value_transform(value) if value_transform else value

    return TAG.sub(sub, template)


def _path_safe(value: str) -> str:
    value = value.replace("/", "_").replace("\\", "_").replace("\x00", "")
    while ".." in value:
        value = value.replace("..", "_")
    return value.strip() or "_"


def _url_safe(value: str) -> str:
    import urllib.parse

    return urllib.parse.quote(value, safe="")


def render_path(template: str, content: str, tags: list[str] | None = None,
                now: datetime.datetime | None = None) -> str:
    """Render for a filesystem path: substituted values can never carry
    separators or .. segments, so [[title]] cannot traverse directories."""
    return render(template, content, tags, now, value_transform=_path_safe)


def render_url(template: str, content: str, tags: list[str] | None = None,
               now: datetime.datetime | None = None) -> str:
    """Render for a URL: substituted values are percent-encoded."""
    return render(template, content, tags, now, value_transform=_url_safe)
