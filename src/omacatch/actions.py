"""Action engine: named step sequences run against one note.

Step kinds (each templated with [[title]], [[body]], [[line|1]], [[date]],
[[tags]] — see templates.py):
- {"type": "clipboard", "text": "[[body]]"}   copy rendered text (wl-copy)
- {"type": "export", "path": tpl, "text": tpl} write rendered text to a file
- {"type": "open-url", "url": tpl}            xdg-open the rendered URL
- {"type": "shell", "command": tpl, "capture": bool}
    sh -c the rendered command; note text on stdin; stdout optionally becomes
    the new text for later steps
- {"type": "script", "code": str, "capture": bool}
    python3 -c code; note text on stdin, stdout captured the same way
- {"type": "archive"} / {"type": "trash"} / {"type": "tag", "name": tpl}

The whole run is one action_runs row: status ok/error with a step-by-step
log. Timeouts default 10 s and hard-cap at 60 s — a hung step never hangs
the app.
"""

from __future__ import annotations

import subprocess
import time

from . import templates
from .store import ARCHIVE, TRASH, Store

DEFAULT_TIMEOUT = 10
MAX_TIMEOUT = 60


class StepError(Exception):
    pass


def _clip_copy(text: str) -> str:
    proc = subprocess.run(["wl-copy"], input=text, text=True,
                          capture_output=True, timeout=DEFAULT_TIMEOUT)
    if proc.returncode != 0:
        raise StepError(f"wl-copy exited {proc.returncode}: {proc.stderr.strip()}")
    return f"clipboard: {len(text)} bytes"


def _export(path: str, text: str) -> str:
    with open(path, "w") as f:
        f.write(text)
    return f"export: wrote {len(text)} bytes to {path}"


def _open_url(url: str) -> str:
    subprocess.Popen(["xdg-open", url],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return f"open-url: {url}"


def _shell(command: str, text: str, timeout: int) -> str:
    proc = subprocess.run(["sh", "-c", command], input=text, text=True,
                          capture_output=True, timeout=timeout)
    if proc.returncode != 0:
        raise StepError(f"shell exited {proc.returncode}: {proc.stderr.strip()}")
    return proc.stdout


def _script(code: str, text: str, timeout: int) -> str:
    proc = subprocess.run(["python3", "-c", code], input=text, text=True,
                          capture_output=True, timeout=timeout)
    if proc.returncode != 0:
        raise StepError(f"script exited {proc.returncode}: {proc.stderr.strip()}")
    return proc.stdout


class ActionRunner:
    def __init__(self, store: Store, clipboard=_clip_copy, open_url=_open_url):
        self.store = store
        self._clipboard = clipboard  # injectable for tests
        self._open_url = open_url

    def run(self, action_id: str, note_id: str | None = None,
            text: str | None = None) -> dict:
        action = self.store.action(action_id)
        if action is None:
            raise KeyError(action_id)
        if note_id:
            note = self.store.get_note(note_id)
            if note:
                text = note["content"]
            tags = self.store.note_tags(note_id)
        else:
            tags = []
        started = time.time()
        log_lines: list[str] = []
        status = "ok"
        t0 = time.perf_counter()
        try:
            for i, step in enumerate(action["steps"]):
                try:
                    log, text = self._one(step, note_id, text, tags)
                    log_lines.append(f"[{i}] {log}")
                except StepError as e:
                    log_lines.append(f"[{i}] error: {e}")
                    status = "error"
                    break
                except subprocess.TimeoutExpired:
                    log_lines.append(f"[{i}] error: timed out")
                    status = "error"
                    break
        except (KeyError, OSError) as e:
            log_lines.append(f"error: {e}")
            status = "error"
        duration_ms = int((time.perf_counter() - t0) * 1000)
        run_id = self.store.log_run(action["id"], note_id, started, duration_ms,
                                    status, "\n".join(log_lines))
        return {"run_id": run_id, "status": status, "log": "\n".join(log_lines),
                "text": text, "duration_ms": duration_ms}

    def _one(self, step: dict, note_id: str | None, text: str,
             tags: list[str]) -> tuple[str, str]:
        kind = step.get("type")
        timeout = min(int(step.get("timeout", DEFAULT_TIMEOUT)), MAX_TIMEOUT)
        if kind == "clipboard":
            body = templates.render(step.get("text", "[[body]]"), text, tags)
            return self._clipboard(body), text
        if kind == "export":
            path = templates.render(step["path"], text, tags)
            body = templates.render(step.get("text", "[[body]]"), text, tags)
            return _export(path, body), text
        if kind == "open-url":
            url = templates.render(step["url"], text, tags)
            self._open_url(url)
            return f"open-url: {url}", text
        if kind == "shell":
            out = _shell(templates.render(step["command"], text, tags), text, timeout)
            if step.get("capture"):
                return f"shell: captured {len(out)} chars", out
            return f"shell: clean, {len(out)} chars stdout", text
        if kind == "script":
            out = _script(step["code"], text, timeout)
            if step.get("capture", True):
                return f"script: captured {len(out)} chars", out
            return "script: ok", text
        if kind == "archive" and note_id:
            self.store.set_folder(note_id, ARCHIVE)
            return "archived", text
        if kind == "trash" and note_id:
            self.store.set_folder(note_id, TRASH)
            return "trashed", text
        if kind == "tag" and note_id:
            name = templates.render(step["name"], text, tags)
            self.store.add_tag(note_id, name)
            return f"tagged: {name}", text
        raise StepError(f"unknown or note-less step type {kind!r}")
