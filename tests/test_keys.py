"""Shortcut routing: bare keys never hijack typing."""

from omacatch import keys


def test_bare_navigation_only_in_list_focus():
    assert keys.resolve(False, False, "j", keys.FOCUS_LIST) == "cursor-down"
    assert keys.resolve(False, False, "k", keys.FOCUS_LIST) == "cursor-up"
    assert keys.resolve(False, False, "j", keys.FOCUS_TEXT) is None
    assert keys.resolve(False, False, "j", keys.FOCUS_OTHER) is None


def test_bare_action_letters_only_in_list_focus():
    assert keys.resolve(False, False, "f", keys.FOCUS_LIST) == "flag"
    assert keys.resolve(False, False, "e", keys.FOCUS_LIST) == "archive"
    assert keys.resolve(False, False, "Delete", keys.FOCUS_LIST) == "trash"
    assert keys.resolve(False, False, "f", keys.FOCUS_TEXT) is None
    assert keys.resolve(False, False, "Return", keys.FOCUS_TEXT) is None
    assert keys.resolve(False, False, "/", keys.FOCUS_TEXT) is None


def test_ctrl_shortcuts_work_in_every_focus():
    for focus in (keys.FOCUS_TEXT, keys.FOCUS_LIST, keys.FOCUS_OTHER):
        assert keys.resolve(True, False, "n", focus) == "new-note"
        assert keys.resolve(True, False, "1", focus) == "toggle-list"
        assert keys.resolve(True, False, "2", focus) == "toggle-actions"
        assert keys.resolve(True, False, "k", focus) == "switcher"
        assert keys.resolve(True, False, "p", focus) == "toggle-preview"
        assert keys.resolve(True, False, "h", focus) == "history"
        assert keys.resolve(True, False, "comma", focus) == "settings"
        assert keys.resolve(True, False, "s", focus) == "save-workspace"
        assert keys.resolve(True, False, "w", focus) == "close-window"
        assert keys.resolve(True, False, "Return", focus) == "run-action"
        assert keys.resolve(True, True, "f", focus) == "focus-mode"


def test_plain_text_is_never_an_action():
    for key in ("a", "x", "q", "t", "5"):
        assert keys.resolve(False, False, key, keys.FOCUS_TEXT) is None
        assert keys.resolve(False, False, key, keys.FOCUS_LIST) is None


def test_ctrl_only_without_key_is_none():
    assert keys.resolve(True, False, None, keys.FOCUS_TEXT) is None
