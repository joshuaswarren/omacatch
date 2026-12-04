"""Action engine: named step sequences run against one note.

Step kinds (templates: [[title]], [[body]], [[line|1]], [[date]], [[tags]] —
see templates.py):
- {"type": "clipboard", "text": "[[body]]"}   copy rendered text (wl-copy)
- {"type": "export", "path": tpl, "text": tpl} write rendered text to a file;
  the path renders through render_path so [[title]] can never traverse
- {"type": "open-url", "url": tpl}            rendered through render_url;
  substituted values are percent-encoded
- {"type": "shell", "command": tpl, "capture": bool}
- {"type": "script", "code": str, "capture": bool}
    The command/code string is NEVER interpolated with note content — note
    data reaches the process only via stdin (full text) and the OMACATCH_UUID
    / OMACATCH_TITLE / OMACATCH_TAGS environment variables. A [[body]] tag in
    a command renders as empty by construction and is a definition mistake.
- {"type": "archive"} / {"type": "trash"} / {"type": "tag", "name": tpl}

Security model: shell/script steps are code. They run only when the user
invokes the action interactively (GUI button / CLI). A URL-triggered run
(omacatch://runAction) is restricted to the non-code steps; a code step in a
URL-triggered run is refused, never executed silently.

The whole run is one action_runs row: status ok/error/refused with a step
log. Timeouts default 10 s and hard-cap at 60 s.
"""

from __future__ import annotations

import os
import subprocess
import time

from . import templates
from .store import ARCHIVE, TRASH, Store

DEFAULT_TIMEOUT = 10
MAX_TIMEOUT = 60


class StepError(Exception):
    pass


class RefusedError(StepError):
    """Code step reached the runner through a non-interactive trigger."""


def _clip_copy(text: str) -> str:
    proc = subprocess.run(["wl-copy"], input=text, text=True,
                          capture_output=True, timeout=DEFAULT_TIMEOUT)
    if proc.returncode != 0:
        raise StepError(f"wl-copy exited {proc.returncode}: {proc.stderr.strip()}")
    return f"clipboard: {len(text)} bytes"


def _export(path: str, text: str) -> str:
    path = os.path.expandvars(os.path.expanduser(path))
    with open(path, "w") as f:
        f.write(text)
    return f"export: wrote {len(text)} bytes to {path}"


def _open_url(url: str) -> str:
    subprocess.Popen(["xdg-open", url],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return f"open-url: {url}"


def _action_env(note_id: str | None, text: str, tags: list[str]) -> dict:
    """Note data reaches code steps as env vars and stdin — never as string
    substitution into the command, so shell/python metacharacters in the note
    cannot change what executes."""
    return {
        **os.environ,
        "OMACATCH_UUID": note_id or "",
        "OMACATCH_TITLE": templates.note_title(text),
        "OMACATCH_TAGS": ",".join(tags),
    }


def _shell(command: str, text: str, timeout: int, env: dict) -> str:
    proc = subprocess.run(["sh", "-c", command], input=text, text=True,
                          capture_output=True, timeout=timeout, env=env)
    if proc.returncode != 0:
        raise StepError(f"shell exited {proc.returncode}: {proc.stderr.strip()}")
    return proc.stdout


def _script(code: str, text: str, timeout: int, env: dict) -> str:
    proc = subprocess.run(["python3", "-c", code], input=text, text=True,
                          capture_output=True, timeout=timeout, env=env)
    if proc.returncode != 0:
        raise StepError(f"script exited {proc.returncode}: {proc.stderr.strip()}")
    return proc.stdout


CODE_STEPS = ("shell", "script")


class ActionRunner:
    def __init__(self, store: Store, clipboard=_clip_copy, open_url=_open_url):
        self.store = store
        self._clipboard = clipboard  # injectable for tests
        self._open_url = open_url

    def run(self, action_id: str, note_id: str | None = None,
            text: str | None = None, allow_code: bool = True) -> dict:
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
            env = _action_env(note_id, text or "", tags)
            for i, step in enumerate(action["steps"]):
                try:
                    if step.get("type") in CODE_STEPS and not allow_code:
                        raise RefusedError(
                            f"step {step.get('type')} is code; actions triggered "
                            "by omacatch:// links are restricted to non-code steps")
                    log, text = self._one(step, note_id, text or "", tags, env)
                    log_lines.append(f"[{i}] {log}")
                except RefusedError as e:
                    log_lines.append(f"[{i}] refused: {e}")
                    status = "refused"
                    break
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
             tags: list[str], env: dict) -> tuple[str, str]:
        kind = step.get("type")
        timeout = min(int(step.get("timeout", DEFAULT_TIMEOUT)), MAX_TIMEOUT)
        if kind == "clipboard":
            body = templates.render(step.get("text", "[[body]]"), text, tags)
            return self._clipboard(body), text
        if kind == "export":
            path = templates.render_path(step["path"], text, tags)
            body = templates.render(step.get("text", "[[body]]"), text, tags)
            return _export(path, body), text
        if kind == "open-url":
            url = templates.render_url(step["url"], text, tags)
            self._open_url(url)
            return f"open-url: {url}", text
        if kind == "shell":
            # Empty-content render: content reaches the process via stdin and
            # OMACATCH_* env vars only, never inside the command string.
            command = templates.render(step["command"], "", [])
            out = _shell(command, text, timeout, env)
            if step.get("capture"):
                return f"shell: captured {len(out)} chars", out
            return f"shell: clean, {len(out)} chars stdout", text
        if kind == "script":
            code = templates.render(step["code"], "", [])
            out = _script(code, text, timeout, env)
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
