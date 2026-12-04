"""Theme: live token CSS, Tokyo Night fallback, partial-theme completion."""


from omacatch import theme


def test_fallback_when_no_theme_file(tmp_path):
    colors = theme.load_colors(tmp_path / "missing.toml")
    assert colors["mode"] == "dark"
    assert colors["background"] == theme.TOKYO_NIGHT["background"]


def test_partial_theme_completes_from_fallback(tmp_path):
    p = tmp_path / "colors.toml"
    p.write_text('mode = "light"\nbackground = "#ffffff"\n')
    colors = theme.load_colors(p)
    assert colors["background"] == "#ffffff"
    assert colors["accent"] == theme.TOKYO_NIGHT["accent"]  # completed
    assert theme.is_dark(colors) is False


def test_css_carries_tokens_and_widget_rules(tmp_path):
    p = tmp_path / "colors.toml"
    p.write_text('mode = "dark"\nbackground = "#101014"\naccent = "#89b4fa"\n')
    css = theme.theme_css(p)
    assert "@define-color background #101014;" in css
    assert "@define-color accent #89b4fa;" in css
    # every major surface is styled
    for selector in ("headerbar", ".text-column", ".drawer", ".statusbar",
                     ".tagpill", "entry", "scrollbar", "mk-heading", "mk-code"):
        assert selector in css


def test_tokyo_night_has_the_full_token_set():
    missing = [t for t in theme.TOKENS if t not in theme.TOKYO_NIGHT]
    assert missing == []


def test_theme_path_env_override(tmp_path, monkeypatch):
    p = tmp_path / "colors.toml"
    p.write_text('mode = "dark"\n')
    monkeypatch.setenv("OMACATCH_THEME_FILE", str(p))
    assert theme.theme_path() == p


def test_broken_theme_file_falls_back(tmp_path):
    p = tmp_path / "colors.toml"
    p.write_text("not toml at all [[[")
    colors = theme.load_colors(p)
    assert colors == theme.TOKYO_NIGHT
