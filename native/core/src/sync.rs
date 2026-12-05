//! The omacatch-sync/1 bundle (the JSON contract the tailnet service and the iPhone app speak)
//! and how a received bundle merges into the local notes.
//!
//! Merge: a note new to this side is created; a note both sides hold with the same text only
//! advances its sync watermark. Otherwise the watermark (the newest version both sides are known
//! to share) decides: a side that has not moved past it is stale and the other side's text
//! stands, with no conflict. When both moved, the newest `modified` wins (ties broken on id) and
//! the losing text is kept as a conflict-copy note, never dropped. Tags and workspaces merge
//! additively. The service's echo of a push this client just made is therefore never a conflict,
//! which a content-only comparison would get wrong while the user keeps typing.

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::engine::Core;
use crate::model::{Folder, Note, Op, new_id, now, title_of};

pub const FORMAT: &str = "omacatch-sync/1";

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct Bundle {
    pub format: String,
    #[serde(default)]
    pub notes: Vec<WireNote>,
    #[serde(default)]
    pub tags: Vec<WireTag>,
    #[serde(default)]
    pub note_tags: Vec<WireNoteTag>,
    #[serde(default)]
    pub workspaces: Vec<WireWorkspace>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub revision: Option<i64>,
}

/// One note row as the service stores it.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WireNote {
    pub id: String,
    pub content: String,
    #[serde(default)]
    pub flagged: i64,
    #[serde(default)]
    pub flag_type: i64,
    #[serde(default)]
    pub folder: i64,
    #[serde(default)]
    pub created: f64,
    #[serde(default)]
    pub modified: f64,
    #[serde(default)]
    pub accessed: f64,
    #[serde(default)]
    pub lat: Option<f64>,
    #[serde(default)]
    pub lon: Option<f64>,
    /// The `modified` this client last shared with the service for this note. A service that
    /// knows the field treats `base >= its modified` as a fast-forward; older services ignore it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub base: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WireTag {
    #[serde(default)]
    pub id: String,
    pub name: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WireNoteTag {
    pub note_id: String,
    pub tag_name: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WireWorkspace {
    #[serde(default)]
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub spec: Value,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Summary {
    pub created: u32,
    pub updated: u32,
    pub conflicted: u32,
    /// The note open in the editor has remote text waiting in `Core::incoming`.
    pub open_changed: bool,
}

/// Remote text for the open note, held until the editor adopts it on its own thread, so no
/// offset-based edit is ever applied to text the editor has not seen.
#[derive(Debug, Clone, PartialEq)]
pub struct Incoming {
    pub id: String,
    pub content: String,
    pub modified: f64,
    /// The stored text when the merge ran; an editor buffer that differs has local edits.
    pub local_at_merge: String,
    /// Both sides moved: the editor's text must be kept as a conflict copy.
    pub conflict: bool,
}

impl Summary {
    pub fn changed(&self) -> bool {
        self.created + self.updated + self.conflicted > 0 || self.open_changed
    }
}

/// The editor adopts remote text for the note it shows, after putting that text in its buffer.
/// `keep` is the editor's own text when it must survive as a conflict copy.
pub fn adopt(core: &mut Core, incoming: &Incoming, keep: Option<String>) {
    let Some(local) = core.state.get(&incoming.id).cloned() else { return };
    if let Some(text) = keep {
        conflict_copy(core, &local, &text, local.modified);
    }
    core.apply(Op::Replace { id: incoming.id.clone(), at: incoming.modified, content: incoming.content.clone() });
    core.apply(Op::Synced { id: incoming.id.clone(), at: incoming.modified });
}

/// The version and tag set uploaded for one note. A push can only clear dirty state that
/// this receipt proves the service saw; edits after export must remain queued.
#[derive(Debug, Clone, PartialEq)]
pub struct SentNote {
    pub id: String,
    pub modified: f64,
    pub tags: Vec<String>,
}

/// The whole store as a bundle, plus a receipt for every note in it.
pub fn export(core: &Core) -> (Bundle, Vec<SentNote>) {
    let mut b = Bundle { format: FORMAT.into(), ..Default::default() };
    let mut sent = Vec::new();
    let mut tag_names = std::collections::BTreeSet::new();
    for (_, n) in core.state.notes() {
        b.notes.push(WireNote {
            id: n.id.clone(),
            content: n.content.clone(),
            flagged: n.flagged as i64,
            flag_type: n.flag_type,
            folder: n.folder as i64,
            created: n.created,
            modified: n.modified,
            accessed: n.accessed,
            lat: n.lat,
            lon: n.lon,
            base: n.synced,
        });
        sent.push(SentNote { id: n.id.clone(), modified: n.modified, tags: n.tags.clone() });
        for t in &n.tags {
            b.note_tags.push(WireNoteTag { note_id: n.id.clone(), tag_name: t.clone() });
            tag_names.insert(t.clone());
        }
    }
    b.tags = tag_names.into_iter().map(|name| WireTag { id: tag_id(&name), name }).collect();
    b.workspaces = core
        .state
        .workspaces
        .iter()
        .map(|(name, spec)| WireWorkspace { id: tag_id(name), name: name.clone(), spec: Value::String(spec.clone()) })
        .collect();
    (b, sent)
}

/// A stable 32-hex id for a name (the service merges tags and workspaces by name; ids only need
/// to exist and stay put).
fn tag_id(name: &str) -> String {
    let a = crc32fast::hash(name.as_bytes());
    let b = crc32fast::hash(format!("{name}\u{1}").as_bytes());
    let c = crc32fast::hash(format!("{name}\u{2}").as_bytes());
    let d = crc32fast::hash(format!("{name}\u{3}").as_bytes());
    format!("{a:08x}{b:08x}{c:08x}{d:08x}")
}

/// Merge `remote` into the store. `pushed` is what this client uploaded in the request that
/// produced `remote` (empty for a plain pull); those versions are shared now.
pub fn merge(core: &mut Core, remote: &Bundle, pushed: &[SentNote]) -> Summary {
    for sent in pushed {
        let Some(local) = core.state.get(&sent.id) else { continue };
        let advance = local.synced.is_none_or(|w| w < sent.modified);
        let clean_tags = local.tag_dirty && local.tags == sent.tags;
        if advance {
            core.apply(Op::Synced { id: sent.id.clone(), at: sent.modified });
        }
        if clean_tags {
            core.apply(Op::TagClean { id: sent.id.clone(), at: sent.modified });
        }
    }
    let mut sum = Summary::default();
    for r in &remote.notes {
        let Some(local) = core.state.get(&r.id).cloned() else {
            core.apply(Op::Put(Note {
                id: r.id.clone(),
                content: r.content.clone(),
                flagged: r.flagged != 0,
                flag_type: r.flag_type,
                folder: Folder::from_i64(r.folder),
                created: r.created,
                modified: r.modified,
                accessed: r.accessed,
                lat: r.lat,
                lon: r.lon,
                tags: Vec::new(),
                tag_dirty: false,
                synced: Some(r.modified),
            }));
            sum.created += 1;
            continue;
        };
        let shared = local.modified.max(r.modified);
        if local.content == r.content {
            if local.synced != Some(shared) {
                core.apply(Op::Synced { id: r.id.clone(), at: shared });
            }
            continue;
        }
        let remote_moved = local.synced.is_none_or(|w| r.modified > w);
        let local_moved = local.synced.is_none_or(|w| local.modified > w);
        if !remote_moved {
            continue;
        }
        let remote_wins = local_moved && (r.modified, r.id.as_str()) > (local.modified, local.id.as_str());
        if core.open.as_deref() == Some(r.id.as_str()) && (!local_moved || remote_wins) {
            core.incoming = Some(Incoming {
                id: r.id.clone(),
                content: r.content.clone(),
                modified: r.modified,
                local_at_merge: local.content.clone(),
                conflict: remote_wins,
            });
            sum.open_changed = true;
            sum.updated += 1;
            continue;
        }
        if !local_moved {
            // the adopted version keeps its own time, so it matches the watermark
            core.apply(Op::Replace { id: r.id.clone(), at: r.modified, content: r.content.clone() });
            core.apply(Op::Synced { id: r.id.clone(), at: r.modified });
            sum.updated += 1;
            continue;
        }
        let (loser_text, loser_modified) =
            if remote_wins { (local.content.as_str(), local.modified) } else { (r.content.as_str(), r.modified) };
        conflict_copy(core, &local, loser_text, loser_modified);
        sum.conflicted += 1;
        if remote_wins {
            core.apply(Op::Replace { id: r.id.clone(), at: r.modified, content: r.content.clone() });
            sum.updated += 1;
        }
        core.apply(Op::Synced { id: r.id.clone(), at: shared });
    }
    for ws in &remote.workspaces {
        if !core.state.workspaces.iter().any(|(n, _)| *n == ws.name) {
            let spec = match &ws.spec {
                Value::String(s) => s.clone(),
                Value::Null => "{}".into(),
                other => other.to_string(),
            };
            core.apply(Op::Workspace { name: ws.name.clone(), spec });
        }
    }
    for nt in &remote.note_tags {
        let Some(local) = core.state.get(&nt.note_id) else { continue };
        if nt.tag_name.is_empty() || local.tags.binary_search(&nt.tag_name).is_ok() {
            continue;
        }
        if local.tag_dirty {
            core.apply(Op::Tag { id: nt.note_id.clone(), name: nt.tag_name.clone(), on: true });
        } else {
            core.apply(Op::TagSynced { id: nt.note_id.clone(), name: nt.tag_name.clone() });
        }
    }
    sum
}

/// The losing text becomes a new note titled "<title> (conflict <UTC stamp>)".
fn conflict_copy(core: &mut Core, like: &Note, text: &str, modified: f64) {
    let at = now();
    let title = match title_of(text) {
        "" => "(empty)",
        t => t,
    };
    let content = format!("{title} (conflict {} UTC)\n\n{text}", utc_stamp(at));
    let id = new_id();
    core.apply(Op::Put(Note { id, content, modified: at.max(modified), accessed: at, tag_dirty: false, synced: None, tags: like.tags.clone(), ..like.clone() }));
}

/// `YYYY-MM-DD HH:MM:SS` for a Unix time, UTC (civil-from-days, no time crate).
pub fn utc_stamp(t: f64) -> String {
    let secs = t.max(0.0) as i64;
    let (days, rem) = (secs.div_euclid(86_400), secs.rem_euclid(86_400));
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = yoe + era * 400 + i64::from(m <= 2);
    format!("{y:04}-{m:02}-{d:02} {:02}:{:02}:{:02}", rem / 3600, rem % 3600 / 60, rem % 60)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::engine::Engine;

    fn engine() -> Engine {
        Engine::open(&std::env::temp_dir().join(format!("omacatch-sync-{}", new_id()))).unwrap()
    }

    fn wire(id: &str, content: &str, modified: f64) -> WireNote {
        WireNote { id: id.into(), content: content.into(), flagged: 0, flag_type: 0, folder: 0, created: 1.0, modified, accessed: modified, lat: None, lon: None, base: None }
    }

    fn bundle(notes: Vec<WireNote>) -> Bundle {
        Bundle { format: FORMAT.into(), notes, ..Default::default() }
    }

    fn count(e: &Engine) -> usize {
        e.call(|c| c.state.notes().count())
    }

    #[test]
    fn new_remote_notes_are_created_and_equal_ones_are_no_ops() {
        let e = engine();
        let b = bundle(vec![wire("a", "hello", 10.0)]);
        let b2 = b.clone();
        assert_eq!(e.call(move |c| merge(c, &b, &[])), Summary { created: 1, ..Default::default() });
        assert_eq!(e.call(move |c| merge(c, &b2, &[])), Summary::default());
        assert_eq!(count(&e), 1);
    }

    #[test]
    fn both_sides_moved_keeps_the_loser_as_a_conflict_copy() {
        let e = engine();
        let b = bundle(vec![wire("a", "base", 10.0)]);
        e.call(move |c| merge(c, &b, &[]));
        e.op(Op::Replace { id: "a".into(), at: 20.0, content: "local edit".into() });
        let b = bundle(vec![wire("a", "remote edit", 4e9)]);
        assert_eq!(e.call(move |c| merge(c, &b, &[])), Summary { updated: 1, conflicted: 1, ..Default::default() });
        let texts = e.call(|c| c.state.notes().map(|(_, n)| n.content.clone()).collect::<Vec<_>>());
        assert!(texts.contains(&"remote edit".to_string()));
        let copy = texts.iter().find(|t| t.starts_with("local edit (conflict ")).unwrap_or_else(|| panic!("{texts:?}"));
        assert!(copy.ends_with("UTC)\n\nlocal edit"), "{copy}");
    }

    #[test]
    fn the_services_echo_of_our_own_push_is_never_a_conflict() {
        let e = engine();
        let n = e.call(|c| c.launch(Some(60)));
        e.op(Op::Splice { id: n.id.clone(), at: 100.0, pos: 0, del: 0, text: "typed".into() });
        let (sent_bundle, sent) = e.call(|c| export(c));
        e.op(Op::Splice { id: n.id.clone(), at: 101.0, pos: 5, del: 0, text: " more".into() });

        let echo = sent_bundle.clone();
        assert_eq!(e.call(move |c| merge(c, &echo, &sent)), Summary::default());
        assert_eq!(e.call(move |c| merge(c, &sent_bundle, &[])), Summary::default(), "a later pull too");
        assert_eq!(count(&e), 1);
        let id = n.id.clone();
        assert_eq!(e.call(move |c| c.note(&id).unwrap().content.clone()), "typed more");
    }

    #[test]
    fn a_remote_edit_to_a_note_we_left_alone_fast_forwards() {
        let e = engine();
        let b = bundle(vec![wire("a", "base", 10.0)]);
        e.call(move |c| merge(c, &b, &[]));
        let b = bundle(vec![wire("a", "other device", 20.0)]);
        assert_eq!(e.call(move |c| merge(c, &b, &[])), Summary { updated: 1, ..Default::default() });
        assert_eq!(count(&e), 1);
    }

    #[test]
    fn an_adopted_remote_version_keeps_its_time_so_the_next_remote_edit_is_not_a_conflict() {
        let e = engine();
        let b = bundle(vec![wire("a", "base", 10.0)]);
        e.call(move |c| merge(c, &b, &[]));
        let b = bundle(vec![wire("a", "edit one", 20.0)]);
        e.call(move |c| merge(c, &b, &[]));
        assert_eq!(e.call(|c| c.note("a").unwrap().modified), 20.0, "remote time, not receive time");
        let b = bundle(vec![wire("a", "edit two", 30.0)]);
        assert_eq!(e.call(move |c| merge(c, &b, &[])), Summary { updated: 1, ..Default::default() });
        assert_eq!(count(&e), 1);
    }

    #[test]
    fn remote_text_for_the_open_note_waits_for_the_editor() {
        let e = engine();
        let b = bundle(vec![wire("a", "base", 10.0)]);
        e.call(move |c| merge(c, &b, &[]));
        e.call(|c| c.open = Some("a".into()));
        let b = bundle(vec![wire("a", "remote", 20.0)]);
        let sum = e.call(move |c| merge(c, &b, &[]));
        assert!(sum.open_changed);
        assert_eq!(e.call(|c| c.note("a").unwrap().content.clone()), "base", "the store did not move under the editor");

        // the editor had typed meanwhile: its text survives as a copy, then the remote text lands
        let incoming = e.call(|c| c.incoming.take()).unwrap();
        assert_eq!(incoming.local_at_merge, "base");
        e.call(move |c| adopt(c, &incoming, Some("base plus typing".into())));
        let texts = e.call(|c| c.state.notes().map(|(_, n)| n.content.clone()).collect::<Vec<_>>());
        assert!(texts.contains(&"remote".to_string()), "{texts:?}");
        assert!(texts.iter().any(|t| t.ends_with("\n\nbase plus typing")), "{texts:?}");
        assert_eq!(e.call(|c| c.note("a").unwrap().synced), Some(20.0));
    }

    #[test]
    fn export_marks_each_pushed_note_with_its_base_watermark() {
        let e = engine();
        let b = bundle(vec![wire("a", "base", 10.0)]);
        e.call(move |c| merge(c, &b, &[]));
        e.op(Op::Replace { id: "a".into(), at: 20.0, content: "local".into() });
        let n = e.call(|c| c.launch(Some(60)));
        let fresh_id = n.id.clone();
        let (exported, _) = e.call(|c| export(c));
        let a = exported.notes.iter().find(|n| n.id == "a").unwrap();
        assert_eq!(a.base, Some(10.0));
        let fresh = exported.notes.iter().find(|n| n.id == fresh_id).unwrap();
        assert_eq!(fresh.base, None);
    }

    #[test]
    fn export_is_the_service_shape() {
        let e = engine();
        let n = e.call(|c| c.launch(Some(60)));
        e.op(Op::Tag { id: n.id.clone(), name: "work".into(), on: true });
        let (b, _) = e.call(|c| export(c));
        let json = serde_json::to_value(&b).unwrap();
        assert_eq!(json["format"], FORMAT);
        assert_eq!(json["notes"][0]["lat"], Value::Null);
        assert_eq!(json["notes"][0]["folder"], 0);
        assert_eq!(json["note_tags"][0]["tag_name"], "work");
        assert_eq!(json["tags"][0]["name"], "work");
        assert!(json.get("revision").is_none());
    }

    #[test]
    fn remote_tags_do_not_mark_a_synced_note_dirty() {
        let e = engine();
        let b = Bundle {
            format: FORMAT.into(),
            notes: vec![wire("a", "base", 10.0)],
            note_tags: vec![WireNoteTag { note_id: "a".into(), tag_name: "remote".into() }],
            ..Default::default()
        };
        e.call(move |c| merge(c, &b, &[]));
        assert_eq!(e.call(|c| c.note("a").unwrap().tags.clone()), ["remote"]);
        assert_eq!(e.call(|c| c.unsynced()), 0, "the service's tag is already synced");
    }

    #[test]
    fn a_push_answer_clears_tag_dirty_without_advancing_the_watermark() {
        let e = engine();
        e.op(Op::Create { id: "a".into(), at: 1.0, folder: Folder::Inbox });
        e.op(Op::Replace { id: "a".into(), at: 2.0, content: "text".into() });
        e.op(Op::Synced { id: "a".into(), at: 2.0 });
        e.op(Op::Tag { id: "a".into(), name: "queued".into(), on: true });
        let (b, sent) = e.call(|c| export(c));
        e.call(move |c| merge(c, &b, &sent));
        assert_eq!(e.call(|c| c.unsynced()), 0, "the service accepted the tag state");
    }

    #[test]
    fn a_tag_added_while_a_push_is_in_flight_stays_queued() {
        let e = engine();
        e.op(Op::Create { id: "a".into(), at: 1.0, folder: Folder::Inbox });
        e.op(Op::Replace { id: "a".into(), at: 2.0, content: "text".into() });
        e.op(Op::Synced { id: "a".into(), at: 2.0 });
        e.op(Op::Tag { id: "a".into(), name: "sent".into(), on: true });
        let (b, sent) = e.call(|c| export(c));

        e.op(Op::Tag { id: "a".into(), name: "after-export".into(), on: true });
        e.call(move |c| merge(c, &b, &sent));
        assert_eq!(e.call(|c| c.unsynced()), 1, "the push did not include the newer tag");

        let (b, sent) = e.call(|c| export(c));
        e.call(move |c| merge(c, &b, &sent));
        assert_eq!(e.call(|c| c.unsynced()), 0, "the next push carries both tags");
    }

    #[test]
    fn utc_stamps() {
        assert_eq!(utc_stamp(0.0), "1970-01-01 00:00:00");
        assert_eq!(utc_stamp(1_796_245_572.0), "2026-12-02 21:06:12");
    }
}
