"""Launch-to-type: reuse-or-fresh, timeouts, empty-note hygiene."""

from omacatch import launch


def test_reuse_within_timeout():
    assert launch.should_reuse(60, 10) is True
    assert launch.should_reuse(60, 59.9) is True


def test_fresh_after_timeout():
    assert launch.should_reuse(60, 61) is False
    assert launch.should_reuse(0, 0.001) is False
    assert launch.should_reuse(0, 0) is False


def test_never_always_reuses():
    assert launch.should_reuse(None, 5) is True
    assert launch.should_reuse(None, 999999) is True


def test_no_note_means_fresh():
    assert launch.should_reuse(60, None) is False
    assert launch.should_reuse(None, None) is False


def test_timeout_from_config():
    assert launch.timeout_from_config(0) == 0
    assert launch.timeout_from_config(3600) == 3600
    assert launch.timeout_from_config(None) == launch.DEFAULT_TIMEOUT
    assert launch.timeout_from_config(-1) is None
    assert launch.timeout_from_config("never") is None
    assert launch.timeout_from_config("junk") == launch.DEFAULT_TIMEOUT
    assert launch.timeout_from_config(True) == launch.DEFAULT_TIMEOUT
    assert launch.timeout_from_config(-5) == 0


def test_untyped_content():
    assert launch.is_untyped("") is True
    assert launch.is_untyped("   \n") is True
    assert launch.is_untyped(None) is True
    assert launch.is_untyped("x") is False


def test_timeout_choices_cover_the_reference_set():
    labels = [label for label, _ in launch.TIMEOUT_CHOICES]
    assert labels == ["0s", "30s", "60s", "5m", "15m", "1h", "Never"]


def test_never_sentinel_round_trips_through_config(tmp_path, monkeypatch):
    from omacatch import paths

    monkeypatch.setenv("OMACATCH_CONFIG_DIR", str(tmp_path))
    paths.save_config({"ui": {"new_note_after_seconds": -1}})
    stored = paths.load_config()["ui"]["new_note_after_seconds"]
    assert launch.timeout_from_config(stored) is None  # explicit Never
    # an absent key stays the default 60s
    assert launch.timeout_from_config(None) == launch.DEFAULT_TIMEOUT
