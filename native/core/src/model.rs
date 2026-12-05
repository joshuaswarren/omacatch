//! The note state and the operations that change it. Every change is an `Op`: the store applies
//! it in memory and appends it to the journal, and replay applies the same `Op`s again, so the
//! in-memory state and the disk can only differ by the unsynced tail of the journal.

use std::collections::HashMap;
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
pub enum Folder {
    Inbox = 0,
    Archive = 1,
    Trash = 2,
}

impl Folder {
    pub fn from_i64(v: i64) -> Self {
        match v {
            1 => Folder::Archive,
            2 => Folder::Trash,
            _ => Folder::Inbox,
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct Note {
    pub id: String,
    pub content: String,
    pub flagged: bool,
    pub flag_type: i64,
    pub folder: Folder,
    pub created: f64,
    pub modified: f64,
    pub accessed: f64,
    pub lat: Option<f64>,
    pub lon: Option<f64>,
    /// Sorted, unique tag names.
    pub tags: Vec<String>,
    /// A tag-only change is still waiting for a push. Content edits use `modified`/`synced`;
    /// tag additions need their own durable mark because they do not move `modified`.
    pub tag_dirty: bool,
    /// The newest `modified` this note and the sync service are known to share.
    pub synced: Option<f64>,
}

impl Note {
    pub fn new(id: String, at: f64, folder: Folder) -> Self {
        Note {
            id,
            content: String::new(),
            flagged: false,
            flag_type: 0,
            folder,
            created: at,
            modified: at,
            accessed: at,
            lat: None,
            lon: None,
            tags: Vec::new(),
            tag_dirty: false,
            synced: None,
        }
    }

    /// The first non-blank line, trimmed.
    pub fn title(&self) -> &str {
        title_of(&self.content)
    }
}

pub fn title_of(content: &str) -> &str {
    content.trim().lines().next().map(str::trim).unwrap_or("")
}

#[derive(Debug, Clone, PartialEq)]
pub enum Op {
    /// A new empty note.
    Create { id: String, at: f64, folder: Folder },
    /// One edit: replace `del` chars at char offset `pos` with `text`. A keystroke is one splice.
    Splice { id: String, at: f64, pos: u32, del: u32, text: String },
    /// Replace the whole content (sync, restore).
    Replace { id: String, at: f64, content: String },
    /// A full row (sync-created notes keep their remote timestamps and tags).
    Put(Note),
    Touch { id: String, at: f64 },
    Move { id: String, folder: Folder },
    Flag { id: String, flagged: bool, flag_type: i64 },
    Tag { id: String, name: String, on: bool },
    /// A tag the service already had; it must not enter the upload queue.
    TagSynced { id: String, name: String },
    Delete { id: String },
    Synced { id: String, at: f64 },
    /// The service accepted the tag set as of `at`; encoded compatibly as a `Synced` record.
    TagClean { id: String, at: f64 },
    Workspace { name: String, spec: String },
}

impl Op {
    /// True for ops that change what a sync push would upload.
    pub fn is_content_change(&self) -> bool {
        !matches!(self, Op::Touch { .. } | Op::Synced { .. } | Op::TagClean { .. })
    }
}

/// All notes, addressed by a stable slot (slots are never reused, so index bitsets stay valid).
#[derive(Default)]
pub struct State {
    pub slots: Vec<Option<Note>>,
    pub by_id: HashMap<String, u32>,
    pub workspaces: Vec<(String, String)>,
}

impl State {
    pub fn get(&self, id: &str) -> Option<&Note> {
        self.by_id.get(id).and_then(|&s| self.slots[s as usize].as_ref())
    }

    pub fn slot(&self, id: &str) -> Option<u32> {
        self.by_id.get(id).copied()
    }

    pub fn notes(&self) -> impl Iterator<Item = (u32, &Note)> {
        self.slots.iter().enumerate().filter_map(|(i, n)| n.as_ref().map(|n| (i as u32, n)))
    }

    fn get_mut(&mut self, id: &str) -> Option<&mut Note> {
        let s = *self.by_id.get(id)?;
        self.slots[s as usize].as_mut()
    }

    fn insert(&mut self, note: Note) -> u32 {
        if let Some(&s) = self.by_id.get(&note.id) {
            self.slots[s as usize] = Some(note);
            return s;
        }
        let s = self.slots.len() as u32;
        self.by_id.insert(note.id.clone(), s);
        self.slots.push(Some(note));
        s
    }

    /// Apply one op. Returns the slot whose text changed (the search index re-reads it), if any.
    /// Ops naming an unknown note are ignored, so a replayed journal can never fail to load.
    pub fn apply(&mut self, op: &Op) -> Option<u32> {
        match op {
            Op::Create { id, at, folder } => Some(self.insert(Note::new(id.clone(), *at, *folder))),
            Op::Put(n) => Some(self.insert(n.clone())),
            Op::Splice { id, at, pos, del, text } => {
                let n = self.get_mut(id)?;
                splice(&mut n.content, *pos as usize, *del as usize, text);
                n.modified = *at;
                n.accessed = *at;
                self.slot(id)
            }
            Op::Replace { id, at, content } => {
                let n = self.get_mut(id)?;
                n.content.clone_from(content);
                n.modified = *at;
                n.accessed = *at;
                self.slot(id)
            }
            Op::Touch { id, at } => {
                self.get_mut(id)?.accessed = *at;
                None
            }
            Op::Move { id, folder } => {
                self.get_mut(id)?.folder = *folder;
                None
            }
            Op::Flag { id, flagged, flag_type } => {
                let n = self.get_mut(id)?;
                n.flagged = *flagged;
                n.flag_type = *flag_type;
                None
            }
            Op::Tag { id, name, on } => {
                let n = self.get_mut(id)?;
                match (n.tags.binary_search(name), on) {
                    (Err(i), true) => {
                        n.tags.insert(i, name.clone());
                        n.tag_dirty = true;
                    }
                    (Ok(i), false) => {
                        n.tags.remove(i);
                    }
                    _ => {}
                }
                None
            }
            Op::Delete { id } => {
                let s = self.by_id.remove(id)?;
                self.slots[s as usize] = None;
                Some(s)
            }
            Op::Synced { id, at } => {
                self.get_mut(id)?.synced = Some(*at);
                None
            }
            Op::TagSynced { id, name } => {
                let n = self.get_mut(id)?;
                if let Err(i) = n.tags.binary_search(name) {
                    n.tags.insert(i, name.clone());
                }
                None
            }
            Op::TagClean { id, at } => {
                let n = self.get_mut(id)?;
                n.synced = Some(n.synced.map_or(*at, |w| w.max(*at)));
                n.tag_dirty = false;
                None
            }
            Op::Workspace { name, spec } => {
                match self.workspaces.iter_mut().find(|(n, _)| n == name) {
                    Some(w) => w.1.clone_from(spec),
                    None => self.workspaces.push((name.clone(), spec.clone())),
                }
                None
            }
        }
    }

    /// The most recently touched note, any folder.
    pub fn latest_active(&self) -> Option<&Note> {
        self.notes().map(|(_, n)| n).max_by(|a, b| a.accessed.total_cmp(&b.accessed))
    }
}

/// Replace `del` chars at char offset `pos` with `text`, clamped to the content.
pub fn splice(s: &mut String, pos: usize, del: usize, text: &str) {
    let start = byte_at(s, pos);
    let end = start + byte_at(&s[start..], del);
    s.replace_range(start..end, text);
}

fn byte_at(s: &str, chars: usize) -> usize {
    if s.is_ascii() {
        return chars.min(s.len());
    }
    s.char_indices().nth(chars).map_or(s.len(), |(b, _)| b)
}

/// Tag-entry text to tag names: comma-separated, trimmed, empties dropped.
pub fn tag_names(input: &str) -> Vec<String> {
    input.split(',').map(str::trim).filter(|t| !t.is_empty()).map(String::from).collect()
}

/// Complete the last comma-separated part of `text` from `known` (the first tag it prefixes).
pub fn complete_tag(text: &str, known: &[String]) -> Option<String> {
    let (head, part) = text.rsplit_once(',').unwrap_or(("", text));
    let want = part.trim_start();
    if want.is_empty() {
        return None;
    }
    let hit = known.iter().find(|k| k.starts_with(want) && k.as_str() != want)?;
    Some(if head.is_empty() { hit.clone() } else { format!("{head}, {hit}") })
}

pub fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

/// 32 lowercase hex characters (a random v4 UUID without dashes).
pub fn new_id() -> String {
    let mut b = [0u8; 16];
    getrandom::fill(&mut b).expect("the OS random source is available");
    b[6] = (b[6] & 0x0f) | 0x40;
    b[8] = (b[8] & 0x3f) | 0x80;
    b.iter().map(|x| format!("{x:02x}")).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn splice_is_char_addressed_and_clamped() {
        let mut s = String::from("héllo");
        splice(&mut s, 1, 1, "e");
        assert_eq!(s, "hello");
        splice(&mut s, 5, 0, " wörld");
        assert_eq!(s, "hello wörld");
        splice(&mut s, 100, 5, "!");
        assert_eq!(s, "hello wörld!");
        splice(&mut s, 7, 100, "");
        assert_eq!(s, "hello w");
    }

    #[test]
    fn ops_on_unknown_notes_are_ignored() {
        let mut st = State::default();
        assert_eq!(st.apply(&Op::Splice { id: "x".into(), at: 1.0, pos: 0, del: 0, text: "a".into() }), None);
        assert!(st.get("x").is_none());
    }

    #[test]
    fn delete_frees_the_id_but_never_reuses_the_slot() {
        let mut st = State::default();
        st.apply(&Op::Create { id: "a".into(), at: 1.0, folder: Folder::Inbox });
        st.apply(&Op::Delete { id: "a".into() });
        assert_eq!(st.apply(&Op::Create { id: "b".into(), at: 2.0, folder: Folder::Inbox }), Some(1));
        assert!(st.get("a").is_none());
    }

    #[test]
    fn tag_input_splits_on_commas_and_trims() {
        assert_eq!(tag_names(" work, home ,,  "), ["work", "home"]);
        assert!(tag_names(" , ").is_empty());
    }

    #[test]
    fn completes_the_last_part() {
        let known = ["home".to_string(), "work".to_string()];
        assert_eq!(complete_tag("wo", &known).as_deref(), Some("work"));
        assert_eq!(complete_tag("home, w", &known).as_deref(), Some("home, work"));
        assert_eq!(complete_tag("work", &known), None, "already whole");
        assert_eq!(complete_tag("", &known), None);
        assert_eq!(complete_tag("x", &known), None);
    }

    #[test]
    fn unicode_tag_names_and_completion_are_preserved() {
        assert_eq!(tag_names(" 🏷️优先级, 日本語 ,, "), ["🏷️优先级", "日本語"]);
        let known = ["日本語".to_string(), "🏷️优先级".to_string()];
        assert_eq!(complete_tag("日", &known).as_deref(), Some("日本語"));
        assert_eq!(complete_tag("日本語, 🏷", &known).as_deref(), Some("日本語, 🏷️优先级"));
    }
}
