//! The store thread. It owns the notes, the journal and the search index; everything else talks
//! to it through a queue, so no caller ever waits on the disk.
//!
//! Group commit: the store thread takes everything queued, applies it in memory and hands the
//! encoded records to the writer thread, which writes everything it has with one `write` and one
//! `fdatasync`, then wakes whoever asked to know it is durable. Nothing waits on a timer: a lone
//! keystroke is on disk one fsync after it arrives. Reads (lists, searches, note content) answer
//! from memory and never queue behind an fsync.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender};
use std::sync::Arc;
use std::thread::JoinHandle;
use std::time::Duration;

use crate::index::Index;
use crate::journal::{self, Disk};
use crate::launch::{self, Timeout};
use crate::model::{Folder, Note, Op, State, new_id, now, title_of};

/// Compact once the journal passes this size.
const COMPACT_AT: u64 = 8 << 20;
/// Notes indexed per idle slice, so a queued command never waits behind a long indexing run.
const INDEX_SLICE: usize = 256;

type Job = Box<dyn FnOnce(&mut Core) + Send>;

enum Cmd {
    Op(Op),
    Exec(Job),
    /// Answered once everything queued before it is on disk.
    Barrier(Sender<()>),
    Stop,
}

#[derive(Default)]
pub struct Counters {
    /// Content-changing ops applied (the sync push compares against what it last uploaded).
    pub edits: AtomicU64,
    /// fdatasync calls made.
    pub fsyncs: AtomicU64,
}

/// A note-list row.
#[derive(Debug, Clone, PartialEq)]
pub struct Row {
    pub id: String,
    pub title: String,
    pub modified: f64,
    pub folder: Folder,
    pub flagged: bool,
}

pub struct Core {
    pub state: State,
    pub index: Index,
    batch: Vec<u8>,
    order: Option<Vec<u32>>,
    pub counters: Arc<Counters>,
    /// The note the editor shows. A sync merge never rewrites it behind the editor's back: the
    /// remote text waits in `incoming` until the editor adopts it (see `sync::adopt`).
    pub open: Option<String>,
    pub incoming: Option<crate::sync::Incoming>,
}

impl Core {
    /// Apply and journal one op (durable at the end of the current batch).
    pub fn apply(&mut self, op: Op) {
        journal::frame(&op, &mut self.batch);
        if op.is_content_change() {
            self.counters.edits.fetch_add(1, Ordering::Relaxed);
            self.order = None;
        }
        if let Some(slot) = self.state.apply(&op) {
            self.index.mark(slot);
        }
    }

    pub fn note(&self, id: &str) -> Option<&Note> {
        self.state.get(id)
    }

    /// Newest-modified first, optionally one folder.
    pub fn list(&mut self, folder: Option<Folder>, limit: usize) -> Vec<Row> {
        let state = &self.state;
        let order = self.order.get_or_insert_with(|| {
            let mut v: Vec<u32> = state.notes().map(|(s, _)| s).collect();
            v.sort_by(|a, b| {
                let (x, y) = (state.slots[*a as usize].as_ref().unwrap(), state.slots[*b as usize].as_ref().unwrap());
                y.modified.total_cmp(&x.modified)
            });
            v
        });
        order
            .iter()
            .filter_map(|&s| self.state.slots[s as usize].as_ref())
            .filter(|n| folder.is_none_or(|f| n.folder == f))
            .take(limit)
            .map(row)
            .collect()
    }

    /// Notes matching every query term, newest-modified first, optionally one folder.
    pub fn search(&mut self, query: &str, folder: Option<Folder>, limit: usize) -> Vec<Row> {
        let mut hits: Vec<&Note> = self
            .index
            .search(&self.state, query)
            .into_iter()
            .filter_map(|s| self.state.slots[s as usize].as_ref())
            .filter(|n| folder.is_none_or(|f| n.folder == f))
            .collect();
        hits.sort_by(|a, b| b.modified.total_cmp(&a.modified));
        hits.into_iter().take(limit).map(row).collect()
    }

    /// Launch-to-type: reopen the last active note inside the timeout, else drop never-typed
    /// notes and start a fresh one. Returns the note to show.
    pub fn launch(&mut self, timeout: Timeout) -> Note {
        let at = now();
        let last = self.state.latest_active().map(|n| (n.id.clone(), at - n.accessed));
        if let Some((id, age)) = &last
            && launch::should_reuse(timeout, Some(*age))
        {
            let id = id.clone();
            self.apply(Op::Touch { id: id.clone(), at });
            return self.state.get(&id).cloned().expect("the last active note exists");
        }
        self.purge_untyped(None);
        let id = new_id();
        self.apply(Op::Create { id: id.clone(), at, folder: Folder::Inbox });
        self.state.get(&id).cloned().expect("just created")
    }

    /// Notes with edits the sync service has not seen.
    pub fn unsynced(&self) -> usize {
        self.state.notes().filter(|(_, n)| n.tag_dirty || n.synced.is_none_or(|w| n.modified > w)).count()
    }

    /// Every tag name in use, sorted, once.
    pub fn tags(&self) -> Vec<String> {
        let mut all: Vec<String> = self.state.notes().flat_map(|(_, n)| n.tags.iter().cloned()).collect();
        all.sort_unstable();
        all.dedup();
        all
    }

    /// Put `id` in the editor: drop never-typed notes left behind, touch it, and return it.
    pub fn open_note(&mut self, id: &str) -> Option<Note> {
        self.state.get(id)?;
        self.purge_untyped(Some(id));
        self.apply(Op::Touch { id: id.to_string(), at: now() });
        self.open = Some(id.to_string());
        self.state.get(id).cloned()
    }

    /// Delete every never-typed note except `keep`; returns how many went.
    pub fn purge_untyped(&mut self, keep: Option<&str>) -> usize {
        let gone: Vec<String> = self
            .state
            .notes()
            .filter(|(_, n)| launch::is_untyped(&n.content) && Some(n.id.as_str()) != keep)
            .map(|(_, n)| n.id.clone())
            .collect();
        for id in &gone {
            self.apply(Op::Delete { id: id.clone() });
        }
        gone.len()
    }
}

fn row(n: &Note) -> Row {
    let t = title_of(&n.content);
    let title = match t.char_indices().nth(120) {
        Some((b, _)) => &t[..b],
        None => t,
    };
    Row { id: n.id.clone(), title: title.to_string(), modified: n.modified, folder: n.folder, flagged: n.flagged }
}

pub struct Engine {
    tx: Sender<Cmd>,
    pub counters: Arc<Counters>,
    pub dir: PathBuf,
    thread: Option<JoinHandle<()>>,
}

impl Engine {
    /// Load the store (snapshot + journal) and start its thread.
    pub fn open(dir: &Path) -> std::io::Result<Engine> {
        let loaded = Disk::open(dir)?;
        let counters = Arc::new(Counters::default());
        let mut core = Core {
            state: loaded.state,
            index: Index::default(),
            batch: Vec::new(),
            order: None,
            counters: counters.clone(),
            open: None,
            incoming: None,
        };
        core.index.mark_all(&core.state);
        let journal_len = loaded.disk.journal_len;
        let (wtx, wrx) = mpsc::channel();
        let wc = counters.clone();
        let writer = std::thread::Builder::new().name("omacatch-journal".into()).spawn(move || write_loop(loaded.disk, wrx, wc))?;
        let (tx, rx) = mpsc::channel();
        let thread = std::thread::Builder::new()
            .name("omacatch-store".into())
            .spawn(move || run(core, journal_len, wtx, writer, rx))?;
        Ok(Engine { tx, counters, dir: dir.to_path_buf(), thread: Some(thread) })
    }

    pub fn op(&self, op: Op) {
        let _ = self.tx.send(Cmd::Op(op));
    }

    /// Run `f` on the store thread; it answers through whatever channel it captured.
    pub fn exec(&self, f: impl FnOnce(&mut Core) + Send + 'static) {
        let _ = self.tx.send(Cmd::Exec(Box::new(f)));
    }

    /// Run `f` on the store thread and wait for its answer (tests, bench, the sync thread).
    pub fn call<R: Send + 'static>(&self, f: impl FnOnce(&mut Core) -> R + Send + 'static) -> R {
        let (tx, rx) = mpsc::channel();
        self.exec(move |c| {
            let _ = tx.send(f(c));
        });
        rx.recv().expect("the store thread is running")
    }

    /// Wait until everything queued so far is on disk.
    pub fn flush(&self) {
        let (tx, rx) = mpsc::channel();
        let _ = self.tx.send(Cmd::Barrier(tx));
        let _ = rx.recv();
    }

    /// A barrier the caller waits on later (the keystroke-to-durable benchmark).
    pub fn barrier(&self) -> Receiver<()> {
        let (tx, rx) = mpsc::channel();
        let _ = self.tx.send(Cmd::Barrier(tx));
        rx
    }
}

impl Drop for Engine {
    fn drop(&mut self) {
        let _ = self.tx.send(Cmd::Stop);
        if let Some(t) = self.thread.take() {
            let _ = t.join();
        }
    }
}

enum Write {
    Bytes(Vec<u8>),
    Barrier(Sender<()>),
    Compact(Vec<u8>),
}

fn run(mut core: Core, mut since_compact: u64, writer: Sender<Write>, writer_thread: JoinHandle<()>, rx: Receiver<Cmd>) {
    let mut stop = false;
    while !stop {
        let first = if core.index.pending() > 0 {
            match rx.recv_timeout(Duration::from_millis(20)) {
                Ok(c) => c,
                Err(RecvTimeoutError::Timeout) => {
                    core.index.refresh(&core.state, INDEX_SLICE);
                    continue;
                }
                Err(RecvTimeoutError::Disconnected) => break,
            }
        } else {
            match rx.recv() {
                Ok(c) => c,
                Err(_) => break,
            }
        };
        let mut barriers = Vec::new();
        let mut next = Some(first);
        while let Some(cmd) = next.take() {
            match cmd {
                Cmd::Op(op) => core.apply(op),
                Cmd::Exec(f) => f(&mut core),
                Cmd::Barrier(tx) => barriers.push(tx),
                Cmd::Stop => stop = true,
            }
            if !stop {
                next = rx.try_recv().ok();
            }
        }
        if !core.batch.is_empty() {
            since_compact += core.batch.len() as u64;
            let _ = writer.send(Write::Bytes(std::mem::take(&mut core.batch)));
        }
        for b in barriers {
            let _ = writer.send(Write::Barrier(b));
        }
        if since_compact > COMPACT_AT || (stop && since_compact > 0) {
            let mut body = Vec::with_capacity(1 << 20);
            journal::snapshot_body(&core.state, &mut body);
            let _ = writer.send(Write::Compact(body));
            since_compact = 0;
        }
    }
    drop(writer);
    let _ = writer_thread.join();
}

/// The writer: everything queued goes out in one write + fdatasync, then its barriers fire.
/// A failed write is retried (the bytes stay queued) until it succeeds.
fn write_loop(mut disk: Disk, rx: Receiver<Write>, counters: Arc<Counters>) {
    let mut pending: Vec<u8> = Vec::new();
    let mut waiting: Vec<Sender<()>> = Vec::new();
    let flush = |disk: &mut Disk, pending: &mut Vec<u8>| {
        while !pending.is_empty() {
            match disk.append(pending) {
                Ok(()) => {
                    counters.fsyncs.fetch_add(1, Ordering::Relaxed);
                    pending.clear();
                }
                Err(e) => {
                    eprintln!("omacatch: journal write failed, retrying: {e}");
                    std::thread::sleep(Duration::from_millis(100));
                }
            }
        }
    };
    while let Ok(first) = rx.recv() {
        let mut next = Some(first);
        while let Some(w) = next.take() {
            match w {
                Write::Bytes(b) => pending.extend_from_slice(&b),
                Write::Barrier(tx) => waiting.push(tx),
                Write::Compact(body) => {
                    flush(&mut disk, &mut pending);
                    if let Err(e) = disk.compact(&body) {
                        eprintln!("omacatch: compaction failed: {e}");
                    }
                }
            }
            next = rx.try_recv().ok();
        }
        flush(&mut disk, &mut pending);
        for b in waiting.drain(..) {
            let _ = b.send(());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn dir() -> PathBuf {
        std::env::temp_dir().join(format!("omacatch-engine-{}", new_id()))
    }

    #[test]
    fn keystrokes_survive_a_reopen() {
        let d = dir();
        let id = {
            let e = Engine::open(&d).unwrap();
            let n = e.call(|c| c.launch(Some(60)));
            for (i, ch) in "hello".chars().enumerate() {
                e.op(Op::Splice { id: n.id.clone(), at: now(), pos: i as u32, del: 0, text: ch.to_string() });
            }
            e.flush();
            std::mem::forget(e); // no clean shutdown: only the journal is on disk
            n.id
        };
        let e = Engine::open(&d).unwrap();
        assert_eq!(e.call(move |c| c.note(&id).unwrap().content.clone()), "hello");
    }

    #[test]
    fn a_compaction_mid_session_loses_nothing_written_before_or_after_it() {
        let d = dir();
        {
            let e = Engine::open(&d).unwrap();
            e.op(Op::Create { id: "big".into(), at: 1.0, folder: Folder::Inbox });
            let chunk = "x".repeat(100_000);
            for i in 0..100 {
                e.op(Op::Replace { id: "big".into(), at: 2.0 + i as f64, content: format!("{i}{chunk}") });
            }
            e.flush(); // > COMPACT_AT: the writer compacts here
            e.op(Op::Splice { id: "big".into(), at: 500.0, pos: 0, del: 0, text: "after ".into() });
            e.flush();
            std::mem::forget(e);
        }
        let snap_gen = std::fs::read_dir(&d).unwrap().filter_map(|f| f.ok()).any(|f| f.file_name() == "journal-1");
        assert!(snap_gen, "compaction moved to generation 1");
        let e = Engine::open(&d).unwrap();
        let text = e.call(|c| c.note("big").unwrap().content.clone());
        assert!(text.starts_with("after 99xxx"), "{}", &text[..20]);
    }

    #[test]
    fn unsynced_counts_notes_edited_since_their_last_sync() {
        let e = Engine::open(&dir()).unwrap();
        for id in ["a", "b"] {
            e.op(Op::Create { id: id.into(), at: 1.0, folder: Folder::Inbox });
        }
        assert_eq!(e.call(|c| c.unsynced()), 2, "never synced");
        e.op(Op::Synced { id: "a".into(), at: 1.0 });
        assert_eq!(e.call(|c| c.unsynced()), 1);
        e.op(Op::Replace { id: "a".into(), at: 5.0, content: "edited".into() });
        assert_eq!(e.call(|c| c.unsynced()), 2, "edited after its sync");
    }

    #[test]
    fn a_tag_only_edit_still_counts_as_unsynced_and_survives_reopen() {
        let d = dir();
        let e = Engine::open(&d).unwrap();
        e.op(Op::Create { id: "a".into(), at: 1.0, folder: Folder::Inbox });
        e.op(Op::Replace { id: "a".into(), at: 2.0, content: "text".into() });
        e.op(Op::Synced { id: "a".into(), at: 2.0 });
        assert_eq!(e.call(|c| c.unsynced()), 0);
        e.op(Op::Tag { id: "a".into(), name: "queued".into(), on: true });
        assert_eq!(e.call(|c| c.unsynced()), 1, "the tag has not reached sync");
        e.flush();
        drop(e);

        let e = Engine::open(&d).unwrap();
        assert_eq!(e.call(|c| c.unsynced()), 1, "the tag queue mark survived restart");
        e.op(Op::Synced { id: "a".into(), at: 2.0 });
        assert_eq!(e.call(|c| c.unsynced()), 1, "a watermark alone does not prove the tag state");
        e.op(Op::TagClean { id: "a".into(), at: 2.0 });
        assert_eq!(e.call(|c| c.unsynced()), 0);
    }

    #[test]
    fn launch_reuses_inside_the_window_and_purges_untyped_outside_it() {
        let e = Engine::open(&dir()).unwrap();
        let first = e.call(|c| c.launch(Some(60)));
        assert_eq!(e.call(|c| c.launch(Some(60))).id, first.id, "reopened");
        let fresh = e.call(|c| c.launch(Some(0)));
        assert_ne!(fresh.id, first.id);
        let id = first.id.clone();
        assert!(e.call(move |c| c.note(&id).is_none()), "the untyped note was purged");
    }

    #[test]
    fn list_and_search_order_by_newest_edit() {
        let e = Engine::open(&dir()).unwrap();
        for (i, t) in ["apple pie", "apple tart", "pear"].iter().enumerate() {
            let id = format!("n{i}");
            e.op(Op::Create { id: id.clone(), at: i as f64, folder: Folder::Inbox });
            e.op(Op::Replace { id, at: 10.0 + i as f64, content: (*t).into() });
        }
        let titles = |rows: Vec<Row>| rows.into_iter().map(|r| r.title).collect::<Vec<_>>();
        assert_eq!(titles(e.call(|c| c.list(None, 10))), ["pear", "apple tart", "apple pie"]);
        assert_eq!(titles(e.call(|c| c.search("app", None, 10))), ["apple tart", "apple pie"]);
        e.op(Op::Splice { id: "n0".into(), at: 99.0, pos: 0, del: 0, text: "fresh ".into() });
        assert_eq!(titles(e.call(|c| c.list(None, 1))), ["fresh apple pie"]);
        e.op(Op::Move { id: "n1".into(), folder: Folder::Archive });
        assert_eq!(titles(e.call(|c| c.search("app", Some(Folder::Inbox), 10))), ["fresh apple pie"]);
        assert_eq!(titles(e.call(|c| c.search("app", Some(Folder::Archive), 10))), ["apple tart"]);
    }

    #[test]
    fn tags_in_use_are_listed_once_sorted() {
        let e = Engine::open(&dir()).unwrap();
        for id in ["a", "b"] {
            e.op(Op::Create { id: id.into(), at: 1.0, folder: Folder::Inbox });
        }
        for (id, tag) in [("a", "work"), ("b", "home"), ("b", "work")] {
            e.op(Op::Tag { id: id.into(), name: tag.into(), on: true });
        }
        assert_eq!(e.call(|c| c.tags()), ["home", "work"]);
    }

    #[test]
    fn opening_a_note_drops_the_untyped_one_left_behind() {
        let e = Engine::open(&dir()).unwrap();
        e.op(Op::Create { id: "kept".into(), at: 1.0, folder: Folder::Archive });
        e.op(Op::Replace { id: "kept".into(), at: 2.0, content: "text".into() });
        let blank = e.call(|c| c.launch(Some(0))).id;
        let opened = e.call(|c| c.open_note("kept")).unwrap();
        assert_eq!(opened.content, "text");
        assert!(opened.accessed > 2.0, "touched");
        assert_eq!(e.call(|c| c.open.clone()).as_deref(), Some("kept"));
        assert!(e.call(move |c| c.note(&blank).is_none()), "the blank note went");
        assert!(e.call(|c| c.open_note("gone")).is_none());
    }
}
