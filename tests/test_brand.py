"""The brand gate must detect the forbidden fragments — without ever
containing them itself. The plaintext is reconstructed from the same encoded
blob the tool uses, and the fixture file is written outside the repo tree."""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import check_brand


def test_fragments_decode():
    frags = check_brand.fragments()
    assert len(frags) == 2
    assert all(len(f) >= 4 for f in frags)


def test_scan_detects_fragment(tmp_path):
    frags = check_brand.fragments()
    bad = tmp_path / "note.txt"
    bad.write_text(f"the {frags[0]}s app is nice")  # plural form must match too
    hits = check_brand.scan([bad], frags)
    assert len(hits) == 1
    clean = tmp_path / "ok.txt"
    clean.write_text("omaspool spools notes durably")
    assert check_brand.scan([clean], frags) == []


def test_scan_case_insensitive(tmp_path):
    frags = check_brand.fragments()
    bad = tmp_path / "note.txt"
    bad.write_text(frags[1].upper() + ".example")
    assert check_brand.scan([bad], frags)


def test_repo_tree_is_clean():
    from check_brand import tracked_files

    frags = check_brand.fragments()
    assert check_brand.scan(tracked_files(), frags) == []
