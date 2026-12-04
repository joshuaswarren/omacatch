"""Markdown rendering for the preview: pure functions, no GUI imports."""

from __future__ import annotations

import html as html_mod
import re

def _inline(s: str) -> str:
    s = html_mod.escape(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"(?<!\*)\*([^*]+?)\*(?!\*)", r"<i>\1</i>", s)
    s = re.sub(r"`([^`]+?)`", r"<tt>\1</tt>", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"<u>\1</u>", s)
    return s


def md_to_pango(text: str) -> str:
    out: list[str] = []
    in_code = False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            out.append(f"<tt>{html_mod.escape(line)}</tt>")
            continue
        stripped = line.strip()
        if not stripped:
            continue
        m = re.match(r"(#{1,6})\s+(.*)", stripped)
        if m:
            size = (13_824 // (2 ** (len(m.group(1)) - 1)))  # 108pt down
            out.append(f"<span size='{size}' weight='bold'>{_inline(m.group(2))}</span>")
            continue
        if stripped.startswith(("- ", "* ")):
            out.append(f"• {_inline(stripped[2:])}")
            continue
        numbered = re.sub(r"^\d+\.\s+", "", stripped)
        if re.match(r"^\d+\.\s+", stripped):
            out.append(f"◦ {_inline(numbered)}")
            continue
        if stripped.startswith("> "):
            out.append(f"<i>▏{_inline(stripped[2:])}</i>")
            continue
        out.append(_inline(stripped))
    return "\n".join(out)


def md_to_html(text: str) -> str:
    parts = ["<html><body style='font-family: monospace'>"]
    in_code = False
    for line in text.splitlines():
        esc = html_mod.escape(line)
        if line.strip().startswith("```"):
            parts.append("</pre>" if in_code else "<pre>")
            in_code = not in_code
            continue
        if in_code:
            parts.append(esc)
            continue
        stripped = line.strip()
        m = re.match(r"(#{1,6})\s+(.*)", stripped)
        if m:
            level = len(m.group(1))
            parts.append(f"<h{level}>{_inline(m.group(2))}</h{level}>")
        elif stripped.startswith(("- ", "* ")):
            parts.append(f"• {_inline(stripped[2:])}<br>")
        elif stripped:
            parts.append(_inline(stripped) + "<br>")
    if in_code:
        parts.append("</pre>")
    parts.append("</body></html>")
    return "".join(parts)


