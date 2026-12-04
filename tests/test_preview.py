from omacatch.markdown_view import md_to_html, md_to_pango


def test_pango_headings_bold_code():
    text = "# Title\nSome **bold** and *ital* and `code`\n- item one\n2. two\n> quote"
    out = md_to_pango(text)
    assert "<span size=" in out and "weight='bold'>Title</span>" in out
    assert "<b>bold</b>" in out and "<i>ital</i>" in out and "<tt>code</tt>" in out
    assert "• item one" in out and "◦ two" in out and "▏quote" in out


def test_pango_escapes_html_and_drops_link_url():
    out = md_to_pango("<script>alert(1)</script> [label](https://x.test)")
    assert "<script>" not in out
    assert "&lt;script&gt;" in out
    assert "label" in out and "https://x.test" not in out


def test_code_fence_preserved():
    text = "```\n<div>raw</div>\n```"
    out = md_to_pango(text)
    assert "<tt>&lt;div&gt;raw&lt;/div&gt;</tt>" in out


def test_html_render():
    out = md_to_html("# H\n\n- a\nplain")
    assert "<h1>" in out and "</pre>" not in out
    assert "• a<br>" in out
    fenced = md_to_html("```\nx\n```")
    assert "<pre>" in fenced and "</pre>" in fenced
