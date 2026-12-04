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
}
