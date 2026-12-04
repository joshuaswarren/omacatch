from omacatch.store import ARCHIVE, INBOX, TRASH, Store


def test_create_and_save_roundtrip(tmp_path):
    store = Store(tmp_path / "t.db")
    note_id = store.create_note("hello")
    note = store.get_note(note_id)
    assert note["content"] == "hello"
    assert note["folder"] == INBOX
    store.save_content(note_id, "hello world")
    assert store.get_note(note_id)["content"] == "hello world"
    store.close()
    fresh = Store(tmp_path / "t.db")
    assert fresh.get_note(note_id)["content"] == "hello world"
    fresh.close()


def test_folders_and_flags(tmp_path):
    store = Store(tmp_path / "t.db")
    a = store.create_note("a")
    b = store.create_note("b")
    store.set_folder(a, ARCHIVE)
    store.set_flag(b, True, flag_type=2)
    assert [n["id"] for n in store.list_notes(folder=INBOX)] == [b]
    assert store.list_notes(flagged=True)[0]["flag_type"] == 2
    store.set_folder(b, TRASH)
    assert store.list_notes(folder=TRASH)[0]["id"] == b


def test_tags(tmp_path):
    store = Store(tmp_path / "t.db")
    a = store.create_note("a")
    b = store.create_note("b")
    store.add_tag(a, "work")
    store.add_tag(b, "work")
    store.add_tag(a, "home")
    assert store.note_tags(a) == ["home", "work"]
    assert len(store.list_notes(tag="work")) == 2
    assert store.list_notes(tag="home")[0]["id"] == a
    store.rename_tag("work", "job")
    assert store.note_tags(b) == ["job"]
    store.remove_tag(a, "home")
    assert store.note_tags(a) == ["job"]
    assert {t["name"]: t["count"] for t in store.all_tags()} == {"job": 2}


def test_workspaces(tmp_path):
    store = Store(tmp_path / "t.db")
    store.save_workspace("daily", {"tags": ["work"], "order": "modified DESC"})
    store.save_workspace("daily", {"tags": ["work"], "order": "created DESC"})
    ws = store.workspace("daily")
    assert ws["spec"]["order"] == "created DESC"
    assert len(store.workspaces()) == 1


def test_revisions_cap_and_restore(tmp_path):
    store = Store(tmp_path / "t.db")
    note_id = store.create_note("v0")
    for i in range(1, 260):
        store.save_content(note_id, f"v{i}")
        store.snapshot(note_id)
    revs = store.revisions(note_id)
    assert len(revs) == 200  # capped
    assert revs[0]["content"] == "v259"  # newest first
    store.restore_revision(note_id, revs[-1]["seq"])
    assert store.get_note(note_id)["content"].startswith("v")
    assert len(store.revisions(note_id)) == 200  # cap applies to restore snapshots too


def test_search_fts_follows_content(tmp_path):
    store = Store(tmp_path / "t.db")
    a = store.create_note("the quick brown fox")
    b = store.create_note("lorem ipsum dolor")
    assert {r["id"] for r in store.search("fox")} == {a}
    assert store.search("ipsum")[0]["id"] == b
    store.save_content(b, "now a fox lives here")
    assert {r["id"] for r in store.search("fox")} == {a, b}
    assert store.search("") == []
    store.delete_note(a)
    assert store.search("fox")[0]["id"] == b


def test_search_is_quote_safe(tmp_path):
    store = Store(tmp_path / "t.db")
    store.create_note('say "hello" aloud')
    # embedded quote must not raise or terminate the token
    hits = store.search('say "hello"')
    assert len(hits) == 1
    # an FTS operator smuggled inside a token stays literal, not logic
    assert store.search('hello"OR"aloud') == []
    # quoted tokens AND together; no note holds all three, so nothing matches
    assert store.search('hello OR aloud') == []
    store.create_note("hello there")
    assert len(store.search("hello")) == 2


def test_rename_tag_collision(tmp_path):
    store = Store(tmp_path / "t.db")
    a = store.create_note("a")
    store.add_tag(a, "work")
    store.add_tag(a, "home")
    assert store.rename_tag("home", "work") is False
    assert store.note_tags(a) == ["home", "work"]
    assert store.rename_tag("home", "job") is True
    assert store.note_tags(a) == ["job", "work"]
