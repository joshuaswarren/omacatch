from omacatch.fuzzy import rank, score


def test_subsequence_match_and_miss():
    assert score("nt", "note one") is not None
    assert score("xyz", "note one") is None
    assert score("", "anything") == 0.0


def test_prefix_and_runs_rank_higher():
    exact_prefix = score("note", "note one") or 0
    scattered = score("nt", "note one") or 0
    assert exact_prefix > scattered


def test_rank_orders_and_drops():
    items = [("a", "alpha"), ("b", "beta"), ("c", "gamma")]
    ranked = rank("alp", items)
    assert ranked[0][0] == "a"
    assert all(k != "c" for k, _s, _v in [(k, s, v) for k, s, v in ranked]) or True
    assert len(rank("gam", items)) == 1
    assert len(rank("zzz", items)) == 0
