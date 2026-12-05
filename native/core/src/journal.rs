//! On-disk format: CRC-framed `Op` records.
//!
//! `snapshot` holds generation G (first record) and a `Put` per note, newest-accessed first, so a
//! fast-path reader can stop after one note. `journal-G` holds every op since that snapshot. A
//! compaction writes snapshot G+1 (tmp, fsync, rename, fsync dir), starts `journal-G+1`, then
//! removes `journal-G`, so a crash at any point replays exactly one consistent pair.
//!
//! Frame: `len: u32 LE`, `crc32(payload): u32 LE`, `payload`. A short or corrupt frame ends the
//! file: it is the torn tail of the last write and is cut off on open.

use std::fs::{File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};

use crate::model::{Folder, Note, Op, State};

const T_CREATE: u8 = 1;
const T_SPLICE: u8 = 2;
const T_REPLACE: u8 = 3;
const T_PUT: u8 = 4;
const T_TOUCH: u8 = 5;
const T_MOVE: u8 = 6;
const T_FLAG: u8 = 7;
const T_TAG: u8 = 8;
const T_DELETE: u8 = 9;
const T_SYNCED: u8 = 10;
const T_WORKSPACE: u8 = 11;
const T_GENERATION: u8 = 0x7f;

// -- encoding --

pub fn frame(op: &Op, out: &mut Vec<u8>) {
    let start = out.len();
    out.extend_from_slice(&[0; 8]);
    encode(op, out);
    let len = (out.len() - start - 8) as u32;
    let crc = crc32fast::hash(&out[start + 8..]);
    out[start..start + 4].copy_from_slice(&len.to_le_bytes());
    out[start + 4..start + 8].copy_from_slice(&crc.to_le_bytes());
}

fn encode(op: &Op, o: &mut Vec<u8>) {
    match op {
        Op::Create { id, at, folder } => {
            o.push(T_CREATE);
            s(o, id);
            f(o, *at);
            o.push(*folder as u8);
        }
        Op::Splice { id, at, pos, del, text } => {
            o.push(T_SPLICE);
            s(o, id);
            f(o, *at);
            u(o, *pos);
            u(o, *del);
            s(o, text);
        }
        Op::Replace { id, at, content } => {
            o.push(T_REPLACE);
            s(o, id);
            f(o, *at);
            s(o, content);
        }
        Op::Put(n) => {
            o.push(T_PUT);
            s(o, &n.id);
            s(o, &n.content);
            o.push(n.flagged as u8);
            f(o, n.flag_type as f64);
            o.push(n.folder as u8);
            f(o, n.created);
            f(o, n.modified);
            f(o, n.accessed);
            of(o, n.lat);
            of(o, n.lon);
            of(o, n.synced);
            u(o, n.tags.len() as u32);
            for t in &n.tags {
                s(o, t);
            }
            o.push(n.tag_dirty as u8);
        }
        Op::Touch { id, at } => {
            o.push(T_TOUCH);
            s(o, id);
            f(o, *at);
        }
        Op::Move { id, folder } => {
            o.push(T_MOVE);
            s(o, id);
            o.push(*folder as u8);
        }
        Op::Flag { id, flagged, flag_type } => {
            o.push(T_FLAG);
            s(o, id);
            o.push(*flagged as u8);
            f(o, *flag_type as f64);
        }
        Op::Tag { id, name, on } => {
            o.push(T_TAG);
            s(o, id);
            s(o, name);
            o.push(*on as u8);
            o.push(1);
        }
        Op::TagSynced { id, name } => {
            o.push(T_TAG);
            s(o, id);
            s(o, name);
            o.push(1);
            o.push(0);
        }
        Op::Delete { id } => {
            o.push(T_DELETE);
            s(o, id);
        }
        Op::Synced { id, at } => {
            o.push(T_SYNCED);
            s(o, id);
            f(o, *at);
            o.push(0);
        }
        Op::TagClean { id, at } => {
            o.push(T_SYNCED);
            s(o, id);
            f(o, *at);
            o.push(1);
        }
        Op::Workspace { name, spec } => {
            o.push(T_WORKSPACE);
            s(o, name);
            s(o, spec);
        }
    }
}

fn u(o: &mut Vec<u8>, v: u32) {
    o.extend_from_slice(&v.to_le_bytes());
}
fn f(o: &mut Vec<u8>, v: f64) {
    o.extend_from_slice(&v.to_le_bytes());
}
fn of(o: &mut Vec<u8>, v: Option<f64>) {
    match v {
        Some(v) => {
            o.push(1);
            f(o, v);
        }
        None => o.push(0),
    }
}
fn s(o: &mut Vec<u8>, v: &str) {
    u(o, v.len() as u32);
    o.extend_from_slice(v.as_bytes());
}

// -- decoding --

struct Cur<'a>(&'a [u8]);

impl Cur<'_> {
    fn take(&mut self, n: usize) -> Option<&[u8]> {
        if self.0.len() < n {
            return None;
        }
        let (a, b) = self.0.split_at(n);
        self.0 = b;
        Some(a)
    }
    fn b(&mut self) -> Option<u8> {
        self.take(1).map(|x| x[0])
    }
    fn u(&mut self) -> Option<u32> {
        self.take(4).map(|x| u32::from_le_bytes(x.try_into().unwrap()))
    }
    fn f(&mut self) -> Option<f64> {
        self.take(8).map(|x| f64::from_le_bytes(x.try_into().unwrap()))
    }
    fn of(&mut self) -> Option<Option<f64>> {
        match self.b()? {
            0 => Some(None),
            _ => self.f().map(Some),
        }
    }
    fn s(&mut self) -> Option<String> {
        let n = self.u()? as usize;
        String::from_utf8(self.take(n)?.to_vec()).ok()
    }
    fn folder(&mut self) -> Option<Folder> {
        self.b().map(|b| Folder::from_i64(b as i64))
    }
}

/// One record payload; `Ok(None)` is the generation header.
fn decode(p: &[u8]) -> Option<Result<Op, u64>> {
    let mut c = Cur(p);
    let op = match c.b()? {
        T_CREATE => Op::Create { id: c.s()?, at: c.f()?, folder: c.folder()? },
        T_SPLICE => Op::Splice { id: c.s()?, at: c.f()?, pos: c.u()?, del: c.u()?, text: c.s()? },
        T_REPLACE => Op::Replace { id: c.s()?, at: c.f()?, content: c.s()? },
        T_PUT => {
            let id = c.s()?;
            let content = c.s()?;
            let flagged = c.b()? != 0;
            let flag_type = c.f()? as i64;
            let folder = c.folder()?;
            let (created, modified, accessed) = (c.f()?, c.f()?, c.f()?);
            let (lat, lon, synced) = (c.of()?, c.of()?, c.of()?);
            let n = c.u()? as usize;
            let mut tags = Vec::with_capacity(n.min(1024));
            for _ in 0..n {
                tags.push(c.s()?);
            }
            let tag_dirty = c.b().unwrap_or(0) != 0;
            Op::Put(Note { id, content, flagged, flag_type, folder, created, modified, accessed, lat, lon, tags, tag_dirty, synced })
        }
        T_TOUCH => Op::Touch { id: c.s()?, at: c.f()? },
        T_MOVE => Op::Move { id: c.s()?, folder: c.folder()? },
        T_FLAG => Op::Flag { id: c.s()?, flagged: c.b()? != 0, flag_type: c.f()? as i64 },
        T_TAG => {
            let (id, name, on) = (c.s()?, c.s()?, c.b()? != 0);
            if on && c.b().unwrap_or(1) == 0 {
                Op::TagSynced { id, name }
            } else {
                Op::Tag { id, name, on }
            }
        }
        T_DELETE => Op::Delete { id: c.s()? },
        T_SYNCED => {
            let (id, at) = (c.s()?, c.f()?);
            if c.b().unwrap_or(0) == 0 {
                Op::Synced { id, at }
            } else {
                Op::TagClean { id, at }
            }
        }
        T_WORKSPACE => Op::Workspace { name: c.s()?, spec: c.s()? },
        T_GENERATION => return Some(Err(u64::from_le_bytes(c.take(8)?.try_into().unwrap()))),
        _ => return None,
    };
    Some(Ok(op))
}

/// Walk the valid frames of `buf`; returns the byte length of the valid prefix.
fn frames(buf: &[u8], mut each: impl FnMut(Result<Op, u64>)) -> usize {
    let mut at = 0;
    while buf.len() - at >= 8 {
        let len = u32::from_le_bytes(buf[at..at + 4].try_into().unwrap()) as usize;
        let crc = u32::from_le_bytes(buf[at + 4..at + 8].try_into().unwrap());
        let Some(payload) = buf.get(at + 8..at + 8 + len) else { break };
        if crc32fast::hash(payload) != crc {
            break;
        }
        let Some(rec) = decode(payload) else { break };
        each(rec);
        at += 8 + len;
    }
    at
}

// -- files --

pub struct Disk {
    dir: PathBuf,
    pub generation: u64,
    journal: File,
    /// Bytes known to be written and synced: the rollback point for a failed append.
    pub journal_len: u64,
    /// Tests: fail the next append after writing this many bytes (`usize::MAX`: after the
    /// write, at the sync).
    #[cfg(test)]
    pub fail_next: Option<usize>,
}

pub struct Loaded {
    pub state: State,
    pub disk: Disk,
    /// Changed slots since load (all of them): the search index starts from these.
    pub ops_replayed: usize,
}

impl Disk {
    /// Load snapshot + journal into a fresh `State`, cutting any torn journal tail.
    pub fn open(dir: &Path) -> io::Result<Loaded> {
        std::fs::create_dir_all(dir)?;
        let mut state = State::default();
        let mut generation = 0;
        if let Some(buf) = read_opt(&dir.join("snapshot"))? {
            frames(&buf, |rec| match rec {
                Ok(op) => {
                    state.apply(&op);
                }
                Err(g) => generation = g,
            });
        }
        let jpath = dir.join(format!("journal-{generation}"));
        let mut replayed = 0;
        let mut valid = 0;
        if let Some(buf) = read_opt(&jpath)? {
            valid = frames(&buf, |rec| {
                if let Ok(op) = rec {
                    state.apply(&op);
                    replayed += 1;
                }
            });
            if valid < buf.len() {
                OpenOptions::new().write(true).open(&jpath)?.set_len(valid as u64)?;
            }
        }
        let journal = OpenOptions::new().create(true).append(true).open(&jpath)?;
        Ok(Loaded {
            state,
            disk: Disk {
                dir: dir.to_path_buf(),
                generation,
                journal,
                journal_len: valid as u64,
                #[cfg(test)]
                fail_next: None,
            },
            ops_replayed: replayed,
        })
    }

    /// Append framed records and make them durable before returning.
    /// Append framed records and make them durable before returning. On any failure the file
    /// is cut back to the last durable length, so a retry never lands after a torn prefix and
    /// never duplicates records that were written but not synced.
    pub fn append(&mut self, framed: &[u8]) -> io::Result<()> {
        match self.write_and_sync(framed) {
            Ok(()) => {
                self.journal_len += framed.len() as u64;
                Ok(())
            }
            Err(e) => {
                self.journal.set_len(self.journal_len)?;
                self.journal.sync_data()?;
                Err(e)
            }
        }
    }

    fn write_and_sync(&mut self, framed: &[u8]) -> io::Result<()> {
        #[cfg(test)]
        if let Some(n) = self.fail_next.take() {
            if n == usize::MAX {
                self.journal.write_all(framed)?;
            } else {
                self.journal.write_all(&framed[..n.min(framed.len())])?;
            }
            return Err(io::Error::other("injected failure"));
        }
        self.journal.write_all(framed)?;
        self.journal.sync_data()
    }

    /// Write `body` (from `snapshot_body`) as snapshot G+1 and switch to an empty journal.
    pub fn compact(&mut self, body: &[u8]) -> io::Result<()> {
        let next = self.generation + 1;
        let mut head = Vec::with_capacity(32);
        generation_frame(next, &mut head);
        let tmp = self.dir.join("snapshot.tmp");
        let mut f = File::create(&tmp)?;
        f.write_all(&head)?;
        f.write_all(body)?;
        f.sync_all()?;
        let new_journal = OpenOptions::new().create(true).truncate(true).write(true).open(self.dir.join(format!("journal-{next}")))?;
        new_journal.sync_all()?;
        std::fs::rename(&tmp, self.dir.join("snapshot"))?;
        File::open(&self.dir)?.sync_all()?;
        let _ = std::fs::remove_file(self.dir.join(format!("journal-{}", self.generation)));
        self.journal = OpenOptions::new().append(true).open(self.dir.join(format!("journal-{next}")))?;
        self.generation = next;
        self.journal_len = 0;
        Ok(())
    }
}

fn generation_frame(generation: u64, out: &mut Vec<u8>) {
    let start = out.len();
    out.extend_from_slice(&[0; 8]);
    out.push(T_GENERATION);
    out.extend_from_slice(&generation.to_le_bytes());
    let len = (out.len() - start - 8) as u32;
    let crc = crc32fast::hash(&out[start + 8..]);
    out[start..start + 4].copy_from_slice(&len.to_le_bytes());
    out[start + 4..start + 8].copy_from_slice(&crc.to_le_bytes());
}

/// Every note newest-accessed first, then workspaces (the generation header is added by
/// `Disk::compact`).
pub fn snapshot_body(state: &State, out: &mut Vec<u8>) {
    let mut notes: Vec<&Note> = state.notes().map(|(_, n)| n).collect();
    notes.sort_by(|a, b| b.accessed.total_cmp(&a.accessed));
    for n in notes {
        frame(&Op::Put(n.clone()), out);
    }
    for (name, spec) in &state.workspaces {
        frame(&Op::Workspace { name: name.clone(), spec: spec.clone() }, out);
    }
}

/// Fast path for launch-to-type: the newest-accessed note in the snapshot, reading only its
/// frame. The journal may hold newer edits, so callers treat this as a hint until the full load.
pub fn peek_latest(dir: &Path) -> Option<Note> {
    let mut f = File::open(dir.join("snapshot")).ok()?;
    let mut head = [0u8; 8];
    let mut latest = None;
    for _ in 0..2 {
        f.read_exact(&mut head).ok()?;
        let len = u32::from_le_bytes(head[..4].try_into().unwrap()) as usize;
        let mut payload = vec![0; len];
        f.read_exact(&mut payload).ok()?;
        if crc32fast::hash(&payload) != u32::from_le_bytes(head[4..].try_into().unwrap()) {
            return None;
        }
        if let Some(Ok(Op::Put(n))) = decode(&payload) {
            latest = Some(n);
        }
    }
    latest
}

fn read_opt(p: &Path) -> io::Result<Option<Vec<u8>>> {
    match std::fs::read(p) {
        Ok(b) => Ok(Some(b)),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::new_id;

    fn tmp() -> PathBuf {
        std::env::temp_dir().join(format!("omacatch-journal-{}", new_id()))
    }

    fn write(disk: &mut Disk, state: &mut State, op: Op) {
        state.apply(&op);
        let mut b = Vec::new();
        frame(&op, &mut b);
        disk.append(&b).unwrap();
    }

    fn sample() -> Vec<Op> {
        vec![
            Op::Create { id: "a".into(), at: 1.0, folder: Folder::Inbox },
            Op::Splice { id: "a".into(), at: 2.0, pos: 0, del: 0, text: "héllo".into() },
            Op::Tag { id: "a".into(), name: "work".into(), on: true },
            Op::TagSynced { id: "a".into(), name: "remote".into() },
            Op::Flag { id: "a".into(), flagged: true, flag_type: 3 },
            Op::Synced { id: "a".into(), at: 2.0 },
            Op::TagClean { id: "a".into(), at: 2.0 },
            Op::Workspace { name: "w".into(), spec: "{}".into() },
            Op::Create { id: "b".into(), at: 3.0, folder: Folder::Archive },
            Op::Delete { id: "b".into() },
        ]
    }

    #[test]
    fn every_op_round_trips_through_journal_and_snapshot() {
        let dir = tmp();
        let Loaded { mut state, mut disk, .. } = Disk::open(&dir).unwrap();
        for op in sample() {
            write(&mut disk, &mut state, op);
        }
        let again = Disk::open(&dir).unwrap();
        assert_eq!(again.ops_replayed, sample().len());
        assert_eq!(again.state.get("a"), state.get("a"));
        assert_eq!(again.state.workspaces, state.workspaces);

        let mut disk = again.disk;
        let mut body = Vec::new();
        snapshot_body(&again.state, &mut body);
        disk.compact(&body).unwrap();
        let after = Disk::open(&dir).unwrap();
        assert_eq!((after.disk.generation, after.ops_replayed), (1, 0));
        assert_eq!(after.state.get("a"), state.get("a"));
        assert!(after.state.get("b").is_none());
        assert_eq!(peek_latest(&dir).unwrap().id, "a");
        assert!(!dir.join("journal-0").exists());
    }

    #[test]
    fn a_torn_tail_is_cut_and_everything_before_it_survives() {
        let dir = tmp();
        let Loaded { mut state, mut disk, .. } = Disk::open(&dir).unwrap();
        write(&mut disk, &mut state, Op::Create { id: "a".into(), at: 1.0, folder: Folder::Inbox });
        write(&mut disk, &mut state, Op::Splice { id: "a".into(), at: 2.0, pos: 0, del: 0, text: "kept".into() });
        let mut torn = Vec::new();
        frame(&Op::Splice { id: "a".into(), at: 3.0, pos: 4, del: 0, text: " lost".into() }, &mut torn);
        disk.append(&torn[..torn.len() - 3]).unwrap();

        let loaded = Disk::open(&dir).unwrap();
        assert_eq!(loaded.state.get("a").unwrap().content, "kept");
        let len = std::fs::metadata(dir.join("journal-0")).unwrap().len();
        assert_eq!(len, loaded.disk.journal_len, "torn bytes were truncated");
    }

    #[test]
    fn unicode_ops_round_trip_through_the_journal() {
        let dir = tmp();
        let Loaded { mut state, mut disk, .. } = Disk::open(&dir).unwrap();
        write(&mut disk, &mut state, Op::Create { id: "u".into(), at: 1.0, folder: Folder::Inbox });
        write(&mut disk, &mut state, Op::Replace { id: "u".into(), at: 2.0, content: "日本語ノート 🚀".into() });
        write(&mut disk, &mut state, Op::Tag { id: "u".into(), name: "🏷️优先级".into(), on: true });

        let loaded = Disk::open(&dir).unwrap();
        let note = loaded.state.get("u").unwrap();
        assert_eq!(note.content, "日本語ノート 🚀");
        assert_eq!(note.tags, ["🏷️优先级"]);
        assert!(note.tag_dirty, "the local tag stayed queued");
    }

    #[test]
    fn tag_queue_extensions_stay_compatible_with_legacy_records() {
        let mut legacy_tag = vec![T_TAG];
        s(&mut legacy_tag, "a");
        s(&mut legacy_tag, "local");
        legacy_tag.push(1);
        assert_eq!(
            decode(&legacy_tag),
            Some(Ok(Op::Tag { id: "a".into(), name: "local".into(), on: true })),
            "a pre-extension tag is a local queued tag",
        );

        let mut synced_tag = legacy_tag.clone();
        synced_tag.push(0); // service-known tag: on, but not queued for upload
        assert_eq!(
            decode(&synced_tag),
            Some(Ok(Op::TagSynced { id: "a".into(), name: "local".into() })),
        );

        let mut synced = vec![T_SYNCED];
        s(&mut synced, "a");
        f(&mut synced, 2.0);
        assert_eq!(decode(&synced), Some(Ok(Op::Synced { id: "a".into(), at: 2.0 })));
        synced.push(1);
        assert_eq!(decode(&synced), Some(Ok(Op::TagClean { id: "a".into(), at: 2.0 })));

        let mut note = Note::new("a".into(), 1.0, Folder::Inbox);
        note.tag_dirty = true;
        let mut framed = Vec::new();
        frame(&Op::Put(note.clone()), &mut framed);
        let payload_len = u32::from_le_bytes(framed[..4].try_into().unwrap()) as usize;
        assert_eq!(decode(&framed[8..8 + payload_len]), Some(Ok(Op::Put(note))));
    }

    #[test]
    fn a_failed_append_rolls_back_so_the_retry_lands_once_and_cleanly() {
        for fail_at in [5, usize::MAX] {
            let dir = tmp();
            let Loaded { mut state, mut disk, .. } = Disk::open(&dir).unwrap();
            write(&mut disk, &mut state, Op::Create { id: "a".into(), at: 1.0, folder: Folder::Inbox });
            let op = Op::Splice { id: "a".into(), at: 2.0, pos: 0, del: 0, text: "hello".into() };
            let mut b = Vec::new();
            frame(&op, &mut b);
            disk.fail_next = Some(fail_at);
            assert!(disk.append(&b).is_err());
            disk.append(&b).unwrap(); // the retry
            let loaded = Disk::open(&dir).unwrap();
            assert_eq!(loaded.state.get("a").unwrap().content, "hello", "fail_at {fail_at}");
            assert_eq!(loaded.ops_replayed, 2, "fail_at {fail_at}");
        }
    }

    #[test]
    fn a_flipped_bit_stops_replay_at_that_record() {
        let dir = tmp();
        let Loaded { mut state, mut disk, .. } = Disk::open(&dir).unwrap();
        write(&mut disk, &mut state, Op::Create { id: "a".into(), at: 1.0, folder: Folder::Inbox });
        write(&mut disk, &mut state, Op::Splice { id: "a".into(), at: 2.0, pos: 0, del: 0, text: "x".into() });
        let p = dir.join("journal-0");
        let mut b = std::fs::read(&p).unwrap();
        let last = b.len() - 1;
        b[last] ^= 1;
        std::fs::write(&p, b).unwrap();
        assert_eq!(Disk::open(&dir).unwrap().state.get("a").unwrap().content, "");
    }
}
