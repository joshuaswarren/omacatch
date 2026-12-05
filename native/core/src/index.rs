//! In-memory word-prefix search. A note's words are lowercase alphanumeric runs; a query term
//! matches any word it prefixes, and every term must match (AND), like the FTS5 prefix search
//! it replaces. A changed note is only marked dirty; it is re-tokenized when the next search
//! needs it (or the store thread is idle), so typing never pays for indexing.
//!
//! Words are interned once (`wid`); each note keeps its sorted word ids and each word its sorted
//! note slots, so re-indexing a note touches only that note's words.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::ops::Bound;

use crate::model::State;

#[derive(Default)]
pub struct Index {
    wids: HashMap<Box<str>, u32>,
    /// The same words in order, for prefix ranges.
    sorted: BTreeMap<Box<str>, u32>,
    postings: Vec<Vec<u32>>,
    words_of: Vec<Vec<u32>>,
    dirty: BTreeSet<u32>,
}

impl Index {
    pub fn mark(&mut self, slot: u32) {
        self.dirty.insert(slot);
    }

    pub fn mark_all(&mut self, state: &State) {
        self.dirty.extend(state.notes().map(|(s, _)| s));
    }

    pub fn pending(&self) -> usize {
        self.dirty.len()
    }

    /// Re-index up to `budget` dirty notes (all of them with `usize::MAX`).
    pub fn refresh(&mut self, state: &State, budget: usize) {
        let mut wids = Vec::new();
        for _ in 0..budget {
            let Some(slot) = self.dirty.pop_first() else { return };
            let s = slot as usize;
            if self.words_of.len() <= s {
                self.words_of.resize_with(s + 1, Vec::new);
            }
            let old = std::mem::take(&mut self.words_of[s]);
            let fresh = old.is_empty();
            for w in old {
                let p = &mut self.postings[w as usize];
                if let Ok(i) = p.binary_search(&slot) {
                    p.remove(i);
                }
            }
            let Some(note) = state.slots[s].as_ref() else { continue };
            wids.clear();
            for w in words(&note.content) {
                wids.push(self.intern(&w));
            }
            wids.sort_unstable();
            wids.dedup();
            for &w in &wids {
                let p = &mut self.postings[w as usize];
                // a first-time slot is the highest so far during the initial build: append
                if fresh && p.last().is_none_or(|&l| l < slot) {
                    p.push(slot);
                } else if let Err(i) = p.binary_search(&slot) {
                    p.insert(i, slot);
                }
            }
            self.words_of[s] = wids.clone();
        }
    }

    fn intern(&mut self, w: &str) -> u32 {
        if let Some(&id) = self.wids.get(w) {
            return id;
        }
        let id = self.postings.len() as u32;
        self.postings.push(Vec::new());
        self.wids.insert(w.into(), id);
        self.sorted.insert(w.into(), id);
        id
    }

    /// Slots matching every term of `query`, ascending; an empty query matches nothing.
    pub fn search(&mut self, state: &State, query: &str) -> Vec<u32> {
        self.refresh(state, usize::MAX);
        let terms: Vec<String> = words(query).map(|w| w.into_owned()).collect();
        if terms.is_empty() {
            return Vec::new();
        }
        let n = state.slots.len().div_ceil(64);
        let mut acc: Option<Vec<u64>> = None;
        for t in &terms {
            let mut bits = vec![0u64; n];
            let range = self.sorted.range::<str, _>((Bound::Included(t.as_str()), Bound::Unbounded));
            for (_, &w) in range.take_while(|(w, _)| w.starts_with(t.as_str())) {
                for &s in &self.postings[w as usize] {
                    bits[s as usize / 64] |= 1 << (s % 64);
                }
            }
            match acc.as_mut() {
                None => acc = Some(bits),
                Some(a) => a.iter_mut().zip(&bits).for_each(|(x, y)| *x &= y),
            }
        }
        let mut out = Vec::new();
        for (i, &w) in acc.unwrap_or_default().iter().enumerate() {
            let mut w = w;
            while w != 0 {
                out.push((i * 64) as u32 + w.trailing_zeros());
                w &= w - 1;
            }
        }
        out
    }
}

/// Lowercase alphanumeric runs; borrowed when already lowercase ASCII.
pub fn words(text: &str) -> impl Iterator<Item = std::borrow::Cow<'_, str>> {
    text.split(|c: char| !c.is_alphanumeric()).filter(|w| !w.is_empty()).map(|w| {
        if w.bytes().all(|b| b.is_ascii() && !b.is_ascii_uppercase()) { w.into() } else { w.to_lowercase().into() }
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::{Folder, Op};

    fn state(texts: &[&str]) -> State {
        let mut st = State::default();
        for (i, t) in texts.iter().enumerate() {
            let id = format!("n{i}");
            st.apply(&Op::Create { id: id.clone(), at: 1.0, folder: Folder::Inbox });
            st.apply(&Op::Replace { id, at: 1.0, content: (*t).into() });
        }
        st
    }

    #[test]
    fn every_term_must_prefix_a_word() {
        let st = state(&["The quick brown Fox", "foxes are quick", "slow dog", "Ünïcode Straße"]);
        let mut ix = Index::default();
        ix.mark_all(&st);
        assert_eq!(ix.search(&st, "fox"), vec![0, 1]);
        assert_eq!(ix.search(&st, "QUI fox"), vec![0, 1]);
        assert_eq!(ix.search(&st, "quick slow"), Vec::<u32>::new());
        assert_eq!(ix.search(&st, "straß"), vec![3]);
        assert_eq!(ix.search(&st, "  "), Vec::<u32>::new());
        assert_eq!(ix.search(&st, "\"OR*"), Vec::<u32>::new());
    }

    #[test]
    fn an_edit_is_seen_by_the_next_search_and_old_words_are_gone() {
        let mut st = state(&["alpha", "alpha beta"]);
        let mut ix = Index::default();
        ix.mark_all(&st);
        assert_eq!(ix.search(&st, "alp"), vec![0, 1]);
        let slot = st.apply(&Op::Replace { id: "n0".into(), at: 2.0, content: "beta".into() }).unwrap();
        ix.mark(slot);
        assert_eq!(ix.search(&st, "alp"), vec![1]);
        assert_eq!(ix.search(&st, "bet"), vec![0, 1]);
        let slot = st.apply(&Op::Delete { id: "n0".into() }).unwrap();
        ix.mark(slot);
        assert_eq!(ix.search(&st, "bet"), vec![1]);
    }

    #[test]
    fn unicode_and_emoji_queries_follow_alphanumeric_tokens() {
        let st = state(&["日本語ノート 🚀42 备份", "emoji only 🚀"]);
        let mut ix = Index::default();
        ix.mark_all(&st);
        assert_eq!(ix.search(&st, "日本語"), vec![0]);
        assert_eq!(ix.search(&st, "备份"), vec![0]);
        assert_eq!(ix.search(&st, "🚀42"), vec![0], "the emoji separates the number token");
        assert_eq!(ix.search(&st, "🚀"), Vec::<u32>::new(), "an emoji-only query has no terms");
    }
}
