"""omacatch:// URL handling.

Verbs (percent-decoded; ||clipboard|| in create-text reads the Wayland
clipboard):
  omacatch://create?text=...          new note from the text
  omacatch://open                     open the main window
  omacatch://append?id=...&text=...   append to a note (id missing = newest)
  omacatch://prepend?id=...&text=...  prepend to a note
  omacatch://search?query=...         open main window filtered to the query
  omacatch://runAction?id=...&text=...  run a stored action; creates the note
                                        from text first when no id is given

parse() returns a dict {verb, params, text} with the ||clipboard|| token
resolved by the caller-supplied clipboard reader (test-injectable).
"""

from __future__ import annotations

import subprocess
import urllib.parse

VERBS = ("create", "open", "append", "prepend", "search", "runaction")


def parse(url: str, clipboard_reader=None) -> dict:
    parsed = urllib.parse.urlsplit(url)
    verb = parsed.netloc or parsed.path.lstrip("/")
    if not verb:
        raise ValueError(f"no verb in {url!r}")
    verb = verb.lower().split("?")[0]
    if verb not in VERBS:
        raise ValueError(f"unknown verb {verb!r}")
    query = parsed.query or (parsed.path.split("?", 1)[1] if "?" in parsed.path else "")
    params = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
    text = params.get("text", "")
    if "||clipboard||" in text:
        if clipboard_reader is None:
            clipboard_reader = _read_clipboard
        text = text.replace("||clipboard||", clipboard_reader())
    return {"verb": verb, "params": params, "text": text}


def _read_clipboard() -> str:
    proc = subprocess.run(["wl-paste", "--no-newline"], capture_output=True,
                          text=True, check=False)
    return proc.stdout


def apply(store, parsed: dict) -> str:
    """Apply a parsed URL to the store; returns a human-readable result."""
    verb, params, text = parsed["verb"], parsed["params"], parsed["text"]
    if verb == "create":
        note_id = store.create_note(text)
        return f"created {note_id}"
    if verb == "open":
        return "open main window"
    if verb == "search":
        return f"search: {params.get('query', '')}"
    if verb in ("append", "prepend"):
        note_id = params.get("id") or _newest(store)
        note = store.get_note(note_id)
        if note is None:
            note_id = store.create_note(text)
            return f"created {note_id} (target missing)"
        if verb == "append":
            store.save_content(note_id, note["content"] + text)
        else:
            store.save_content(note_id, text + note["content"])
        return f"{verb}ed {len(text)} chars into {note_id}"
    if verb == "runaction":
        action_id = params.get("id", "")
        if not store.action(action_id):
            raise ValueError(f"unknown action {action_id!r}")
        note_id = params.get("id_note") or (store.create_note(text) if text else None)
        from .actions import ActionRunner

        # URL-triggered runs are never interactive: code steps are refused.
        result = ActionRunner(store).run(action_id, note_id=note_id, allow_code=False)
        return f"run: {result['status']}"
    raise ValueError(f"unhandled verb {verb!r}")


def _newest(store) -> str:
    rows = store.list_notes(folder=None, order="modified DESC", )
    if not rows:
        raise ValueError("no notes exist")
    return rows[0]["id"]
