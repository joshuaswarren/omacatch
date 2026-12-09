"""Window shortcut routing.

Bare j/k/f/e/Delete/Return// must never be hijacked while the user is
typing (TextView or any Entry): those are characters. Bare navigation keys
apply only when the note LIST has focus. Everything else is Ctrl-modified
and works from any focus.

resolve(ctrl, shift, key, focus) -> action name or None. Pure and
headless-testable; window.py maps the returned names to methods.
"""

from __future__ import annotations

FOCUS_TEXT = "text"      # editor TextView or any editable entry
FOCUS_LIST = "list"      # the note-list browser
FOCUS_OTHER = "other"    # buttons, chrome

GLOBAL_ACTIONS: dict[tuple[bool, bool, str], str] = {
    (True, False, "n"): "new-note",
    (True, False, "1"): "toggle-list",
    (True, False, "2"): "toggle-actions",
    (True, False, "k"): "switcher",
    (True, False, "p"): "toggle-preview",
    (True, False, "h"): "history",
    (True, False, "comma"): "settings",
    (True, False, "s"): "save-workspace",
    (True, False, "r"): "refresh-list",
    (True, False, "w"): "close-window",
    (True, False, "Return"): "run-action",
    (True, False, "KP_Enter"): "run-action",
}

LIST_ACTIONS = {
    "j": "cursor-down", "Down": "cursor-down",
    "k": "cursor-up", "Up": "cursor-up",
    "Return": "open", "KP_Enter": "open",
    "Escape": "clear-selection",
    "f": "flag", "e": "archive", "Delete": "trash", "BackSpace": "trash",
}

TEXT_ACTIONS: dict[tuple[bool, bool, str], str] = {
    (True, True, "f"): "focus-mode",
}


def resolve(ctrl: bool, shift: bool, key: str | None,
            focus: str) -> str | None:
    if key is None:
        return None
    if ctrl:
        action = GLOBAL_ACTIONS.get((ctrl, shift, key))
        if action:
            return action
        return TEXT_ACTIONS.get((ctrl, shift, key))
    if focus == FOCUS_LIST:
        return LIST_ACTIONS.get(key)
    return None
