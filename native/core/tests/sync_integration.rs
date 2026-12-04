//! Mock-service coverage for the Rust sync client and worker.
//!
//! The service here speaks the same wire contract as `server/omacatch_sync.py`, including the
//! per-note `base` watermark added for the fast-forward path. It keeps just enough state to prove
//! that GET, POST, ETag reuse, conflict answers, offline retries, and worker-thread isolation all
//! behave the way the real service expects.

use std::collections::{BTreeMap, BTreeSet};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::atomic::{AtomicBool, AtomicI64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, mpsc};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use omacatch_core::config::SyncConfig;
use omacatch_core::engine::Engine;
use omacatch_core::model::{Op, new_id, title_of};
use omacatch_core::net::{Client, Event, Syncer, Timings};
use omacatch_core::sync::{Bundle, FORMAT, WireNote, utc_stamp};

#[derive(Debug, Clone)]
struct Request {
    method: String,
    auth: Option<String>,
    if_none_match: Option<String>,
    body: Vec<u8>,
    at: Instant,
}

struct Server {
    requests: Arc<Mutex<Vec<Request>>>,
    state: Arc<Mutex<Bundle>>,
    stop: Arc<AtomicBool>,
    thread: Option<JoinHandle<()>>,
    base: String,
}

impl Server {
    fn start(bundle: Bundle) -> Server {
        Self::start_with_failures(bundle, 0)
    }

    fn start_with_failures(bundle: Bundle, fail_posts: usize) -> Server {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let addr = listener.local_addr().unwrap();
        let requests = Arc::new(Mutex::new(Vec::new()));
        let state = Arc::new(Mutex::new(bundle));
        let revision = Arc::new(AtomicI64::new(0));
        let fail_posts = Arc::new(AtomicUsize::new(fail_posts));
        let stop = Arc::new(AtomicBool::new(false));
        let thread = {
            let requests = requests.clone();
            let state = state.clone();
            let revision = revision.clone();
            let fail_posts = fail_posts.clone();
            let stop = stop.clone();
            std::thread::Builder::new()
                .name("omacatch-test-service".into())
                .spawn(move || serve(listener, requests, state, revision, fail_posts, stop))
                .unwrap()
        };
        Server {
            requests,
            state,
            stop,
            thread: Some(thread),
            base: format!("http://{addr}"),
        }
    }

    fn requests(&self) -> Vec<RequestSnapshot> {
        self.requests
            .lock()
            .unwrap()
            .iter()
            .map(|r| RequestSnapshot {
                method: r.method.clone(),
                auth: r.auth.clone(),
                if_none_match: r.if_none_match.clone(),
                body: r.body.clone(),
                at: r.at,
            })
            .collect()
    }

    fn post_times(&self) -> Vec<Instant> {
        self.requests()
            .into_iter()
            .filter(|r| r.method == "POST")
            .map(|r| r.at)
            .collect()
    }

    fn note(&self, id: &str) -> Option<WireNote> {
        self.state
            .lock()
            .unwrap()
            .notes
            .iter()
            .find(|n| n.id == id)
            .cloned()
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
        if let Some(t) = self.thread.take() {
            let _ = t.join();
        }
    }
}

#[derive(Debug)]
struct RequestSnapshot {
    method: String,
    auth: Option<String>,
    if_none_match: Option<String>,
    body: Vec<u8>,
    at: Instant,
}

fn serve(
    listener: TcpListener,
    requests: Arc<Mutex<Vec<Request>>>,
    state: Arc<Mutex<Bundle>>,
    revision: Arc<AtomicI64>,
    fail_posts: Arc<AtomicUsize>,
    stop: Arc<AtomicBool>,
) {
    while !stop.load(Ordering::Relaxed) {
        match listener.accept() {
            Ok((stream, _)) => {
                if let Ok(req) = read_request(stream.try_clone().unwrap()) {
                    requests.lock().unwrap().push(Request {
                        at: Instant::now(),
                        ..req
                    });
                    let req = requests.lock().unwrap().last().unwrap().clone();
                    let (status, body, extra) = answer(&req, &state, &revision, &fail_posts);
                    respond(stream, status, body, extra);
                }
            }
            Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                std::thread::sleep(Duration::from_millis(2))
            }
            Err(_) => break,
        }
    }
}

fn read_request(stream: TcpStream) -> std::io::Result<Request> {
    stream.set_read_timeout(Some(Duration::from_secs(2)))?;
    let mut reader = BufReader::new(&stream);
    let mut line = String::new();
    reader.read_line(&mut line)?;
    let mut parts = line.split_whitespace();
    let method = parts.next().unwrap_or("").to_string();
    let _path = parts.next().unwrap_or("").to_string();
    let mut auth = None;
    let mut if_none_match = None;
    let mut length = 0usize;
    loop {
        line.clear();
        if reader.read_line(&mut line)? == 0 || line.trim().is_empty() {
            break;
        }
        let Some((name, value)) = line.split_once(':') else {
            continue;
        };
        match name.trim().to_ascii_lowercase().as_str() {
            "authorization" => auth = Some(value.trim().to_string()),
            "if-none-match" => if_none_match = Some(value.trim().to_string()),
            "content-length" => length = value.trim().parse().unwrap_or(0),
            _ => {}
        }
    }
    let mut body = vec![0; length];
    reader.read_exact(&mut body)?;
    Ok(Request {
        method,
        auth,
        if_none_match,
        body,
        at: Instant::now(),
    })
}

fn answer(
    req: &Request,
    state: &Arc<Mutex<Bundle>>,
    revision: &Arc<AtomicI64>,
    fail_posts: &Arc<AtomicUsize>,
) -> (u16, Vec<u8>, Vec<(String, String)>) {
    if req.auth.as_deref() != Some("Bearer test-token") {
        return (401, Vec::new(), Vec::new());
    }
    let rev = revision.load(Ordering::Relaxed);
    let etag = format!("\"rev-{rev}\"");
    match req.method.as_str() {
        "GET" => {
            if req.if_none_match.as_deref() == Some(etag.as_str()) {
                return (304, Vec::new(), vec![("ETag".into(), etag)]);
            }
            let mut body = serde_json::to_value(&*state.lock().unwrap()).unwrap();
            body["revision"] = rev.into();
            (
                200,
                serde_json::to_vec(&body).unwrap(),
                vec![
                    ("ETag".into(), etag),
                    ("X-Revision".into(), rev.to_string()),
                ],
            )
        }
        "POST" => {
            if fail_posts.load(Ordering::Relaxed) > 0 {
                fail_posts.fetch_sub(1, Ordering::Relaxed);
                return (503, Vec::new(), Vec::new());
            }
            let Ok(incoming) = serde_json::from_slice::<Bundle>(&req.body) else {
                return (400, Vec::new(), Vec::new());
            };
            if incoming.format != FORMAT {
                return (400, Vec::new(), Vec::new());
            }
            let rev = revision.fetch_add(1, Ordering::Relaxed) + 1;
            let (merged, created, updated, conflicted) =
                service_merge(&mut state.lock().unwrap(), incoming, rev);
            *state.lock().unwrap() = merged.clone();
            let body = serde_json::to_vec(&merged).unwrap();
            (
                200,
                body,
                vec![
                    ("ETag".into(), format!("\"rev-{rev}\"")),
                    ("X-Revision".into(), rev.to_string()),
                    ("X-Merge-Created".into(), created.to_string()),
                    ("X-Merge-Updated".into(), updated.to_string()),
                    ("X-Merge-Conflicted".into(), conflicted.to_string()),
                ],
            )
        }
        _ => (404, Vec::new(), Vec::new()),
    }
}

fn respond(mut stream: TcpStream, status: u16, body: Vec<u8>, extra: Vec<(String, String)>) {
    let reason = match status {
        200 => "OK",
        304 => "Not Modified",
        400 => "Bad Request",
        401 => "Unauthorized",
        404 => "Not Found",
        503 => "Service Unavailable",
        _ => "Error",
    };
    let mut head = format!(
        "HTTP/1.1 {status} {reason}\r\nContent-Length: {}\r\nConnection: close\r\n",
        body.len()
    );
    if !body.is_empty() {
        head.push_str("Content-Type: application/json\r\n");
    }
    for (name, value) in extra {
        head.push_str(&format!("{name}: {value}\r\n"));
    }
    head.push_str("\r\n");
    let _ = stream.write_all(head.as_bytes());
    let _ = stream.write_all(&body);
}

fn service_merge(stored: &mut Bundle, incoming: Bundle, revision: i64) -> (Bundle, u32, u32, u32) {
    let mut notes: BTreeMap<String, WireNote> = stored
        .notes
        .drain(..)
        .map(|mut n| {
            n.base = None;
            (n.id.clone(), n)
        })
        .collect();
    let (mut created, mut updated, mut conflicted) = (0, 0, 0);
    let mut conflict_n = 0;
    for row in incoming.notes {
        let Some(local) = notes.get(&row.id).cloned() else {
            let mut row = row;
            row.base = None;
            notes.insert(row.id.clone(), row);
            created += 1;
            continue;
        };
        if local.content == row.content {
            continue;
        }
        let fast_forward = row
            .base
            .is_some_and(|b| b >= local.modified && row.modified > local.modified);
        if fast_forward {
            let mut row = row;
            row.base = None;
            notes.insert(row.id.clone(), row);
            updated += 1;
            continue;
        }
        let remote_wins = (row.modified, row.id.as_str()) > (local.modified, local.id.as_str());
        let loser = if remote_wins {
            local.clone()
        } else {
            row.clone()
        };
        conflict_n += 1;
        let copy = conflict_copy(&loser, conflict_n);
        notes.insert(copy.id.clone(), copy);
        conflicted += 1;
        if remote_wins {
            let mut row = row;
            row.base = None;
            notes.insert(row.id.clone(), row);
            updated += 1;
        }
    }
    let mut tags = stored.tags.clone();
    let mut names: BTreeSet<String> = tags.iter().map(|t| t.name.clone()).collect();
    for tag in incoming.tags {
        if names.insert(tag.name.clone()) {
            tags.push(tag);
        }
    }
    let mut note_tags = stored.note_tags.clone();
    let mut links: BTreeSet<(String, String)> = note_tags
        .iter()
        .map(|t| (t.note_id.clone(), t.tag_name.clone()))
        .collect();
    for tag in incoming.note_tags {
        if notes.contains_key(&tag.note_id)
            && links.insert((tag.note_id.clone(), tag.tag_name.clone()))
        {
            note_tags.push(tag);
        }
    }
    let mut workspaces = stored.workspaces.clone();
    let mut ws_names: BTreeSet<String> = workspaces.iter().map(|w| w.name.clone()).collect();
    for ws in incoming.workspaces {
        if ws_names.insert(ws.name.clone()) {
            workspaces.push(ws);
        }
    }
    (
        Bundle {
            format: FORMAT.into(),
            notes: notes.into_values().collect(),
            tags,
            note_tags,
            workspaces,
            revision: Some(revision),
        },
        created,
        updated,
        conflicted,
    )
}

fn conflict_copy(loser: &WireNote, n: u32) -> WireNote {
    let mut copy = loser.clone();
    copy.id = format!("conflict-{n}");
    copy.accessed = 2_000.0;
    copy.base = None;
    let title = match title_of(&loser.content) {
        "" => "(empty)",
        t => t,
    };
    copy.content = format!(
        "{title} (conflict {} UTC)\n\n{}",
        utc_stamp(2_000.0),
        loser.content
    );
    copy
}

fn wire(id: &str, content: &str, modified: f64) -> WireNote {
    WireNote {
        id: id.into(),
        content: content.into(),
        flagged: 0,
        flag_type: 0,
        folder: 0,
        created: 1.0,
        modified,
        accessed: modified,
        lat: None,
        lon: None,
        base: None,
    }
}

fn bundle(notes: Vec<WireNote>) -> Bundle {
    Bundle {
        format: FORMAT.into(),
        notes,
        ..Default::default()
    }
}

fn token_file() -> std::path::PathBuf {
    let path = std::env::temp_dir().join(format!("omacatch-sync-token-{}", new_id()));
    std::fs::write(&path, "test-token\n").unwrap();
    path
}

fn cfg(server: &Server) -> SyncConfig {
    SyncConfig {
        url: server.base.clone(),
        token_file: token_file(),
    }
}

fn wait_for<T>(what: &str, mut f: impl FnMut() -> Option<T>) -> T {
    let deadline = Instant::now() + Duration::from_secs(5);
    loop {
        if let Some(v) = f() {
            return v;
        }
        assert!(Instant::now() < deadline, "timed out waiting for {what}");
        std::thread::sleep(Duration::from_millis(5));
    }
}

#[test]
fn client_uses_the_service_contract_and_sends_the_base_watermark() {
    let server = Server::start(bundle(vec![wire("a", "stored", 100.0)]));
    let mut client = Client::new(cfg(&server));

    let first = client.get().unwrap().unwrap();
    assert_eq!(first.revision, Some(0));
    assert_eq!(first.notes[0].content, "stored");
    assert!(
        client.get().unwrap().is_none(),
        "the second GET reuses the ETag"
    );

    let requests = server.requests();
    assert_eq!(requests[0].method, "GET");
    assert_eq!(requests[0].auth.as_deref(), Some("Bearer test-token"));
    assert_eq!(requests[1].if_none_match.as_deref(), Some("\"rev-0\""));

    let mut push = bundle(vec![wire("a", "stored plus local", 101.0)]);
    push.notes[0].base = Some(100.0);
    let merged = client.post(&push).unwrap();
    assert_eq!(merged.revision, Some(1));
    assert_eq!(
        merged.notes.len(),
        1,
        "base made this a fast-forward, not a conflict"
    );
    assert_eq!(merged.notes[0].content, "stored plus local");
    assert_eq!(
        merged.notes[0].base, None,
        "the service never returns client bookkeeping"
    );
    assert_eq!(server.note("a").unwrap().content, "stored plus local");

    let post = server
        .requests()
        .into_iter()
        .find(|r| r.method == "POST")
        .unwrap();
    assert_eq!(post.auth.as_deref(), Some("Bearer test-token"));
    let sent: serde_json::Value = serde_json::from_slice(&post.body).unwrap();
    assert_eq!(sent["notes"][0]["base"], 100.0);
    assert!(
        client.get().unwrap().is_none(),
        "the POST response refreshed the ETag"
    );
}

#[test]
fn a_push_from_an_older_base_keeps_both_texts_as_a_conflict() {
    let server = Server::start(bundle(vec![wire("a", "stored edit", 110.0)]));
    let mut client = Client::new(cfg(&server));
    let mut push = bundle(vec![wire("a", "local edit", 111.0)]);
    push.notes[0].base = Some(100.0);

    let merged = client.post(&push).unwrap();
    assert_eq!(merged.notes.len(), 2);
    assert_eq!(merged.notes[0].content, "local edit");
    assert!(
        merged.notes[1].content.ends_with("stored edit"),
        "{}",
        merged.notes[1].content
    );
}

#[test]
fn syncer_queues_unsynced_startup_edits_and_retries_with_backoff() {
    let dir = std::env::temp_dir().join(format!("omacatch-sync-engine-{}", new_id()));
    let engine = Arc::new(Engine::open(&dir).unwrap());
    engine.op(Op::Create {
        id: "queued".into(),
        at: 100.0,
        folder: omacatch_core::model::Folder::Inbox,
    });
    engine.op(Op::Replace {
        id: "queued".into(),
        at: 101.0,
        content: "typed while offline".into(),
    });
    engine.flush();

    let server = Server::start_with_failures(bundle(Vec::new()), 2);
    let timings = Timings {
        push_after: Duration::from_millis(20),
        pull_every: Duration::from_secs(60),
        retry_initial: Duration::from_millis(30),
        retry_max: Duration::from_millis(60),
        tick: Duration::from_millis(5),
    };
    let (tx, rx) = mpsc::channel();
    let caller = std::thread::current().id();
    let worker_names = Arc::new(Mutex::new(Vec::new()));
    let names = worker_names.clone();
    let syncer = Syncer::start_with(engine, cfg(&server), timings, move |ev| {
        names
            .lock()
            .unwrap()
            .push(std::thread::current().name().unwrap_or("").to_string());
        let _ = tx.send((std::thread::current().id(), ev));
    });

    let mut events = Vec::new();
    wait_for("three POST attempts and a success", || {
        while let Ok(ev) = rx.try_recv() {
            events.push(ev);
        }
        (server.post_times().len() >= 3
            && events.iter().any(|(_, ev)| matches!(ev, Event::Synced(_))))
        .then_some(())
    });
    drop(syncer);

    let posts = server.post_times();
    assert!(
        posts[1].duration_since(posts[0]) >= timings.retry_initial,
        "first retry came too early"
    );
    assert!(
        posts[2].duration_since(posts[1]) >= timings.retry_max,
        "second retry did not use the doubled backoff"
    );
    assert_eq!(
        server.note("queued").unwrap().content,
        "typed while offline"
    );
    let offline = events
        .iter()
        .filter(|(_, ev)| matches!(ev, Event::Offline(_)))
        .count();
    assert_eq!(
        offline, 2,
        "two failed pushes stayed queued and reported offline"
    );
    assert!(
        events.iter().all(|(id, _)| *id != caller),
        "events must leave the sync worker"
    );
    assert!(
        worker_names
            .lock()
            .unwrap()
            .iter()
            .all(|n| n == "omacatch-sync")
    );
}

#[test]
fn syncer_pulls_remote_notes_without_a_local_edit() {
    let dir = std::env::temp_dir().join(format!("omacatch-sync-engine-{}", new_id()));
    let engine = Arc::new(Engine::open(&dir).unwrap());
    let server = Server::start(bundle(vec![wire("remote", "from the service", 200.0)]));
    let timings = Timings {
        push_after: Duration::from_secs(60),
        pull_every: Duration::from_millis(20),
        retry_initial: Duration::from_millis(30),
        retry_max: Duration::from_millis(60),
        tick: Duration::from_millis(5),
    };
    let (tx, rx) = mpsc::channel();
    let caller = std::thread::current().id();
    let sync_engine = engine.clone();
    let syncer = Syncer::start_with(engine, cfg(&server), timings, move |ev| {
        let _ = tx.send((std::thread::current().id(), ev));
    });

    let mut events = Vec::new();
    wait_for("the remote note and its sync event", || {
        while let Ok(ev) = rx.try_recv() {
            events.push(ev);
        }
        (sync_engine.call(|c| c.note("remote").is_some())
            && events
                .iter()
                .any(|(_, ev)| matches!(ev, Event::Synced(s) if s.created == 1)))
        .then_some(())
    });
    drop(syncer);

    assert_eq!(
        sync_engine.call(|c| c.note("remote").unwrap().content.clone()),
        "from the service"
    );
    let requests = server.requests();
    assert!(requests.iter().any(|r| r.method == "GET"));
    assert!(
        requests.iter().all(|r| r.method != "POST"),
        "a remote-only pull must not turn into a push"
    );
    assert!(
        events.iter().all(|(id, _)| *id != caller),
        "events must leave the sync worker"
    );
}
