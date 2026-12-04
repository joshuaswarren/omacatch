import datetime

from omacatch import templates


def test_title_body_line_tags():
    content = "Meeting notes\nsecond line\nthird line"
    assert templates.note_title(content) == "Meeting notes"
    out = templates.render("[[title]]|[[line|2]]|[[line|9]]|", content, ["a", "b"])
    assert out == "Meeting notes|second line||"
    assert templates.render("[[tags]]", content, ["work", "home"]) == "work,home"
    assert templates.render("[[tags]]", content) == ""


def test_date_and_body():
    content = "hello\nworld"
    now = datetime.datetime(2026, 12, 4, 15, 30)
    out = templates.render("[[date]] [[body]]", content, [], now)
    assert out == "2026-12-04 hello\nworld"


def test_unknown_tag_passes_through():
    out = templates.render("[[nonexistent]] stays", "x")
    assert out == "[[nonexistent]] stays"


def test_render_in_path():
    content = "My Note\nbody here"
    now = datetime.datetime(2026, 12, 4)
    out = templates.render("/tmp/[[date]]-[[title]].md", content, [], now)
    assert out == "/tmp/2026-12-04-My Note.md"
