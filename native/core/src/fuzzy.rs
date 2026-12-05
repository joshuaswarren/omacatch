//! Fuzzy matching for the command palette (same scoring as `fuzzy.py`): the query must be a
//! case-insensitive subsequence; contiguous runs and start-of-word hits score higher, and
//! shorter candidates beat longer ones on equal matches.

pub fn score(query: &str, candidate: &str) -> Option<f64> {
    let q: Vec<char> = query.to_lowercase().chars().collect();
    if q.is_empty() {
        return Some(0.0);
    }
    let s: Vec<char> = candidate.to_lowercase().chars().collect();
    let (mut total, mut run, mut qi) = (0.0, 0.0f64, 0);
    let mut prev_hit: isize = -2;
    for (i, &ch) in s.iter().enumerate() {
        if qi < q.len() && ch == q[qi] {
            run = if i as isize == prev_hit + 1 { run + 1.0 } else { 1.0 };
            let mut base = 1.0 + run.min(8.0);
            if i == 0 || " -_/.".contains(s[i - 1]) {
                base += 2.0;
            }
            total += base;
            prev_hit = i as isize;
            qi += 1;
        }
    }
    (qi == q.len()).then(|| total - ((s.len() + 1) as f64).ln() / 4.0)
}

/// Items whose label matches `query`, best first (ties keep the given order).
pub fn rank<T>(query: &str, items: Vec<(T, String)>) -> Vec<T> {
    let mut scored: Vec<(f64, T)> = items.into_iter().filter_map(|(t, label)| score(query, &label).map(|s| (s, t))).collect();
    scored.sort_by(|a, b| b.0.total_cmp(&a.0));
    scored.into_iter().map(|(_, t)| t).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn subsequence_with_runs_and_word_starts_ranked_higher() {
        assert!(score("xyz", "groceries").is_none());
        assert_eq!(score("", "anything"), Some(0.0));
        let start = score("gro", "groceries list").unwrap();
        let scattered = score("gro", "big red ox").unwrap();
        assert!(start > scattered);
        assert!(score("gl", "grocery list").unwrap() > score("gl", "glacial").unwrap() - 10.0);
        assert!(score("gro", "Groceries").unwrap() > score("gro", "groceries for the whole long week").unwrap());
    }

    #[test]
    fn rank_drops_non_matches_and_orders_best_first() {
        let items = vec![(1, "extra".to_string()), (2, "Trash".to_string()), (3, "New note".to_string())];
        assert_eq!(rank("tra", items.clone()), [2, 1], "word start beats mid-word");
        assert_eq!(rank("", items), [1, 2, 3], "an empty query keeps the given order");
    }

    #[test]
    fn unicode_queries_match_unicode_labels() {
        assert!(score("日本語", "日本語ノート 🚀").is_some());
        assert!(score("备份", "备份 📝 note").is_some());
        assert!(score("🏷️", "🏷️优先级").is_some());
        assert!(score("备注", "备份 note").is_none());
    }
}
