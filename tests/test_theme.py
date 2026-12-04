from omaspool import theme

FIXTURE = """
mode = "dark"
background = "#1d2021"
foreground = "#fbf1c7"
muted = "#928374"
accent = "#83a598"
red = "#cc241d"
bogus_token = "#123456"
"""


def test_load_colors_filters_tokens(tmp_path):
    p = tmp_path / "colors.toml"
    p.write_text(FIXTURE)
    colors = theme.load_colors(p)
    assert colors["background"] == "#1d2021"
    assert colors["mode"] == "dark"
    assert "bogus_token" not in colors


def test_define_color_css(tmp_path):
    p = tmp_path / "colors.toml"
    p.write_text(FIXTURE)
    css = theme.theme_css(p)
    assert "@define-color background #1d2021;" in css
    assert "@define-color accent #83a598;" in css
    assert "bogus" not in css


def test_is_dark(tmp_path):
    p = tmp_path / "colors.toml"
    p.write_text(FIXTURE)
    assert theme.is_dark(theme.load_colors(p))
    p.write_text(FIXTURE.replace('mode = "dark"', 'mode = "light"'))
    assert not theme.is_dark(theme.load_colors(p))


def test_theme_path_env_override(tmp_path, monkeypatch):
    p = tmp_path / "colors.toml"
    p.write_text(FIXTURE)
    monkeypatch.setenv("OMASPOOL_THEME_FILE", str(p))
    assert theme.theme_path() == p
    assert theme.load_colors()["accent"] == "#83a598"
