//! Real-service native soak. bench/soak-check.sh starts server/omacatch_sync.py on loopback,
//! seeds it, and runs this driver against independent Engine stores in one temporary directory.
//!
//! Usage: soak_check <url> <token-file> <workdir> [--notes N] [--skip-scenarios]

use std::collections::BTreeSet;
use std::fs::OpenOptions;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{Arc, mpsc::{self, Receiver}};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use omacatch_core::config::SyncConfig;
use omacatch_core::engine::Engine;
use omacatch_core::fuzzy;
use omacatch_core::journal;
use omacatch_core::model::{self, Folder, Op, now};
use omacatch_core::net::{Client, Event, Syncer, Timings};
use omacatch_core::sync::{self, Bundle};

type NoteShape = (String, String, i64, i64, i64, u64, u64, u64, Option<u64>, Option<u64>);
type Shape = (
    BTreeSet<NoteShape>,
    BTreeSet<(String, String)>,
    BTreeSet<String>,
    BTreeSet<(String, String)>,
);

struct Opts {
    url: String,
    token: PathBuf,
    root: PathBuf,
    notes: usize,
    scenarios: bool,
}

fn ms(t: Instant) -> f64 {
    t.elapsed().as_secs_f64() * 1e3
}

fn fail(what: &str) -> ! {
    eprintln!("FAIL: {what}");
    std::process::exit(1);
}

fn check(ok: bool, what: &str) {
    if !ok {
        fail(what);
    }
}

fn opts() -> Opts {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.len() < 3 {
        fail("usage: soak_check <url> <token-file> <workdir> [--notes N] [--skip-scenarios]");
    }
    let mut notes = 10_000;
    let mut scenarios = true;
    let mut i = 3;
    while i < args.len() {
        match args[i].as_str() {
            "--notes" => {
                i += 1;
                notes = args.get(i).and_then(|s| s.parse().ok()).unwrap_or_else(|| fail("--notes needs a number"));
            }
            "--skip-scenarios" => scenarios = false,
            _ => fail("usage: soak_check <url> <token-file> <workdir> [--notes N] [--skip-scenarios]"),
        }
        i += 1;
    }
    Opts { url: args[0].clone(), token: PathBuf::from(&args[1]), root: PathBuf::from(&args[2]), notes, scenarios }
}

fn cfg(url: &str, token: &Path) -> SyncConfig {
    SyncConfig { url: url.to_string(), token_file: token.to_path_buf() }
}

fn spec_text(v: &serde_json::Value) -> String {
    match v {
        serde_json::Value::String(s) => s.clone(),
        other => serde_json::to_string(other).expect("workspace spec serializes"),
    }
}

/// Every observable bundle fact except service/client bookkeeping (`revision`, `base`, tag ids).
fn shape(b: &Bundle) -> Shape {
    let notes = b
        .notes
        .iter()
        .map(|n| {
            (
                n.id.clone(),
                n.content.clone(),
                n.flagged,
                n.flag_type,
                n.folder,
                n.created.to_bits(),
                n.modified.to_bits(),
                n.accessed.to_bits(),
                n.lat.map(f64::to_bits),
                n.lon.map(f64::to_bits),
            )
        })
        .collect();
    let links = b.note_tags.iter().map(|t| (t.note_id.clone(), t.tag_name.clone())).collect();
    let tags = b.tags.iter().map(|t| t.name.clone()).collect();
    let workspaces = b.workspaces.iter().map(|w| (w.name.clone(), spec_text(&w.spec))).collect();
    (notes, links, tags, workspaces)
}

fn merge(e: &Engine, remote: &Bundle) -> sync::Summary {
    let r = remote.clone();
    e.call(move |c| sync::merge(c, &r, &[]))
}

fn pull(e: &Engine, client: &mut Client) -> Bundle {
    let remote = client.get().expect("GET").expect("the service has a library");
    merge(e, &remote);
    remote
}

fn pull_changed(e: &Engine, client: &mut Client) -> Option<Bundle> {
    let remote = client.get().expect("GET")?;
    merge(e, &remote);
    Some(remote)
}

fn export_shape(e: &Engine) -> Shape {
    let (bundle, _) = e.call(|c| sync::export(c));
    shape(&bundle)
}

fn note_shape(e: &Engine, id: &str) -> (String, Vec<String>) {
    let id = id.to_string();
    e.call(move |c| {
        let n = c.note(&id).unwrap_or_else(|| panic!("note {id}"));
        (n.content.clone(), n.tags.clone())
    })
}

fn search_ids(e: &Engine, query: &str) -> Vec<String> {
    let q = query.to_string();
    e.call(move |c| c.search(&q, None, 20).into_iter().map(|r| r.id).collect())
}

fn wait_event(rx: &Receiver<Event>, want: impl Fn(&Event) -> bool, what: &str) -> Event {
    let deadline = Instant::now() + Duration::from_secs(15);
    loop {
        let left = deadline.saturating_duration_since(Instant::now());
        match rx.recv_timeout(left.max(Duration::from_millis(1))) {
            Ok(event) if want(&event) => return event,
            Ok(_) => {
                if Instant::now() >= deadline {
                    fail(what);
                }
            }
            Err(_) => fail(what),
        }
    }
}

fn post_in_thread(mut client: Client, bundle: Bundle) -> JoinHandle<(Client, Result<Bundle, String>)> {
    thread::spawn(move || {
        let answer = client.post(&bundle);
        (client, answer)
    })
}

fn fast_timings() -> Timings {
    Timings {
        push_after: Duration::from_millis(20),
        pull_every: Duration::from_secs(30),
        retry_initial: Duration::from_millis(10),
        retry_max: Duration::from_millis(50),
        tick: Duration::from_millis(5),
    }
}

fn bench_queries(e: &Engine, expected: usize) {
    let t = Instant::now();
    let listed = e.call(|c| c.list(None, 20).len());
    let list_ms = ms(t);
    check(listed > 0, "the reopened store lists notes");
    let t = Instant::now();
    let hits = e.call(|c| c.search("note", None, 20).len());
    let search_ms = ms(t);
    check(hits > 0, "the reopened store searches the pulled library");
    let items = e.call(|c| {
        c.state.notes().map(|(_, n)| (n.id.clone(), n.title().to_string())).collect::<Vec<_>>()
    });
    let t = Instant::now();
    let ranked = fuzzy::rank("note", items).len();
    let rank_ms = ms(t);
    check(ranked > 0, "the reopened store ranks note titles");
    println!("soak list_ms {list_ms:.3}");
    println!("soak search_ms {search_ms:.3}");
    println!("soak title_rank_ms {rank_ms:.3}");
    assert!(expected > 0);
}

fn unicode_contract() {
    let known = vec!["🏷️优先级".to_string(), "日本語".to_string()];
    assert_eq!(model::tag_names(" 🏷️优先级, 日本語 ,, "), known);
    assert_eq!(model::complete_tag("日", &known).as_deref(), Some("日本語"));
    assert!(fuzzy::score("日本語", "日本語ノート 🚀").is_some());
    assert!(fuzzy::score("备份", "备份 📝 note").is_some());
}

fn main() {
    let o = opts();
    std::fs::create_dir_all(&o.root).expect("workdir");
    let mut service = Client::new(cfg(&o.url, &o.token));
    let mut client_a = Client::new(cfg(&o.url, &o.token));
    let mut client_b = Client::new(cfg(&o.url, &o.token));

    unicode_contract();

    let t = Instant::now();
    let remote0 = service.get().expect("GET").expect("the seeded library");
    let get_ms = ms(t);
    check(remote0.notes.len() == o.notes, "the seeded service has the requested library size");
    check(remote0.note_tags.iter().all(|t| !t.tag_name.is_empty()), "seeded tag links have names");

    let dir_a = o.root.join("device-a");
    let mut a = Engine::open(&dir_a).expect("open device A");
    let t = Instant::now();
    merge(&a, &remote0);
    a.flush();
    let merge_ms = ms(t);
    check(export_shape(&a) == shape(&remote0), "device A pulled the exact service shape");
    println!("soak notes {}", remote0.notes.len());
    println!("soak get_parse_ms {get_ms:.3}");
    println!("soak merge_fsync_ms {merge_ms:.3}");

    let (bundle, sent) = a.call(|c| sync::export(c));
    let t = Instant::now();
    let answer = client_a.post(&bundle).expect("first POST");
    let post_ms = ms(t);
    let s = a.call(move |c| sync::merge(c, &answer, &sent));
    check(s.created == 0 && s.conflicted == 0, "the first whole-store push changes nothing");
    check(a.call(|c| c.unsynced()) == 0, "nothing waits after the first push");
    println!("soak first_post_ms {post_ms:.3}");

    let service_state = service.get().expect("GET after first push").expect("revision changed");
    check(shape(&service_state) == shape(&remote0), "the first push preserved service shape");

    if o.scenarios {
        let dir_b = o.root.join("device-b");
        let b = Engine::open(&dir_b).expect("open device B");
        let remote_for_b = pull(&b, &mut client_b);
        check(shape(&remote_for_b) == shape(&service_state), "device B pulled the same library");
        check(export_shape(&b) == shape(&service_state), "device B shape matches the service");

        let shared = remote0.notes.iter().max_by(|x, y| x.id.cmp(&y.id)).expect("a note").id.clone();
        let base = remote0.notes.iter().find(|n| n.id == shared).expect("shared note").modified;
        let at_a = now() + 10.0;
        let at_b = at_a + 10.0;
        a.op(Op::Replace { id: shared.clone(), at: at_a, content: "device A won the race".into() });
        b.op(Op::Replace { id: shared.clone(), at: at_b, content: "device B wrote later".into() });
        a.flush();
        b.flush();
        check(at_a > base && at_b > at_a, "the concurrent edits have deterministic times");

        let (bundle_a, sent_a) = a.call(|c| sync::export(c));
        let (bundle_b, sent_b) = b.call(|c| sync::export(c));
        let post_a = post_in_thread(client_a, bundle_a);
        let post_b = post_in_thread(client_b, bundle_b);
        let (returned_a, answer_a) = post_a.join().expect("device A POST thread");
        let (returned_b, answer_b) = post_b.join().expect("device B POST thread");
        client_a = returned_a;
        client_b = returned_b;
        let answer_a = answer_a.expect("device A POST");
        let answer_b = answer_b.expect("device B POST");
        a.call(move |c| sync::merge(c, &answer_a, &sent_a));
        b.call(move |c| sync::merge(c, &answer_b, &sent_b));
        pull_changed(&a, &mut client_a);
        pull_changed(&b, &mut client_b);
        let remote_conflict = service.get().expect("GET final").expect("final revision");
        check(remote_conflict.notes.len() == remote0.notes.len() + 1, "one divergent loser became one conflict copy");
        check(
            remote_conflict.notes.iter().any(|n| n.id == shared && n.content == "device B wrote later"),
            "the newest concurrent edit won on the service",
        );
        check(
            remote_conflict.notes.iter().any(|n| n.id != shared && n.content.contains("(conflict") && n.content.ends_with("device A won the race")),
            "the losing concurrent edit survived as a conflict copy",
        );
        check(export_shape(&a) == shape(&remote_conflict), "device A converged after the conflict");
        check(export_shape(&b) == shape(&remote_conflict), "device B converged after the conflict");
        check(a.call(|c| c.unsynced()) == 0 && b.call(|c| c.unsynced()) == 0, "both devices are synced");
        println!("soak concurrent_conflict PASS");

        let unicode_id = "unicode-note".to_string();
        let unicode_at = now() + 20.0;
        b.op(Op::Create { id: unicode_id.clone(), at: unicode_at, folder: Folder::Inbox });
        b.op(Op::Replace {
            id: unicode_id.clone(),
            at: unicode_at + 0.001,
            content: "日本語ノート 🚀\n\nEmoji token 🚀42, naïve café, 备份 note".into(),
        });
        b.op(Op::Tag { id: unicode_id.clone(), name: "🏷️优先级".into(), on: true });
        b.op(Op::Tag { id: unicode_id.clone(), name: "日本語".into(), on: true });
        b.flush();
        let (unicode_bundle, unicode_sent) = b.call(|c| sync::export(c));
        let unicode_answer = client_b.post(&unicode_bundle).expect("Unicode POST");
        b.call(move |c| sync::merge(c, &unicode_answer, &unicode_sent));
        let remote_unicode = service.get().expect("GET Unicode").expect("Unicode revision");
        pull_changed(&a, &mut client_a);
        let (content, tags) = note_shape(&a, &unicode_id);
        check(content.contains("日本語ノート 🚀"), "Unicode content reached device A");
        check(tags == ["日本語".to_string(), "🏷️优先级".to_string()], "Unicode tags reached device A sorted");
        check(search_ids(&a, "日本語") == [unicode_id.clone()], "Unicode search hits the note");
        check(search_ids(&a, "🚀42").contains(&unicode_id), "the emoji-adjacent token is searchable");
        check(search_ids(&a, "🚀").is_empty(), "an emoji-only query indexes no terms");
        check(shape(&remote_unicode) == export_shape(&a), "device A matches the Unicode service state");
        println!("soak unicode_search PASS");

        a.flush();
        drop(a);
        let t = Instant::now();
        a = Engine::open(&dir_a).expect("reopen device A");
        let reopen_ms = ms(t);
        check(export_shape(&a) == shape(&remote_unicode), "a restart preserved the converged store");
        check(search_ids(&a, "日本語") == [unicode_id], "Unicode search survives restart");
        println!("soak restart_ms {reopen_ms:.3}");

        let off_dir = o.root.join("device-offline");
        let offline_engine = Arc::new(Engine::open(&off_dir).expect("open offline device"));
        let (offline_tx, offline_rx) = mpsc::channel();
        let dead = Syncer::start_with(
            offline_engine.clone(),
            cfg("http://127.0.0.1:1", &o.token),
            fast_timings(),
            move |event| {
                let _ = offline_tx.send(event);
            },
        );
        let offline_id = "offline-note".to_string();
        let offline_at = now() + 30.0;
        offline_engine.op(Op::Create { id: offline_id.clone(), at: offline_at, folder: Folder::Inbox });
        offline_engine.op(Op::Replace { id: offline_id.clone(), at: offline_at + 0.001, content: "typed while the service was down".into() });
        offline_engine.op(Op::Tag { id: offline_id.clone(), name: "キュー".into(), on: true });
        offline_engine.flush();
        wait_event(&offline_rx, |e| matches!(e, Event::Offline(_)), "the dead endpoint did not report offline");
        check(offline_engine.call(|c| c.unsynced()) == 1, "the offline edit stayed queued");
        drop(dead);
        drop(offline_engine);

        let offline_engine = Engine::open(&off_dir).expect("restart offline device");
        check(offline_engine.call(|c| c.unsynced()) == 1, "the offline edit survived restart");
        let offline_engine = Arc::new(offline_engine);
        let (live_tx, live_rx) = mpsc::channel();
        let live = Syncer::start_with(offline_engine.clone(), cfg(&o.url, &o.token), fast_timings(), move |event| {
            let _ = live_tx.send(event);
        });
        wait_event(&live_rx, |e| matches!(e, Event::Synced(_)), "the restarted device did not sync");
        check(offline_engine.call(|c| c.unsynced()) == 0, "the restarted device drained its queue");
        drop(live);
        let remote_offline = service.get().expect("GET offline").expect("offline revision");
        check(
            remote_offline.notes.iter().any(|n| n.id == "offline-note" && n.content == "typed while the service was down"),
            "the queued note reached the service after reconnect",
        );
        check(
            remote_offline.note_tags.iter().any(|t| t.note_id == "offline-note" && t.tag_name == "キュー"),
            "the queued Unicode tag reached the service after reconnect",
        );

        // A tag-only edit does not move `modified`; it still has to survive restart as queued.
        offline_engine.op(Op::Tag { id: "offline-note".into(), name: "restart-tag".into(), on: true });
        offline_engine.flush();
        drop(offline_engine);
        let offline_engine = Arc::new(Engine::open(&off_dir).expect("restart tag-only device"));
        check(offline_engine.call(|c| c.unsynced()) == 1, "the tag-only edit stayed queued across restart");
        let (live_tx, live_rx) = mpsc::channel();
        let live = Syncer::start_with(offline_engine.clone(), cfg(&o.url, &o.token), fast_timings(), move |event| {
            let _ = live_tx.send(event);
        });
        wait_event(&live_rx, |e| matches!(e, Event::Synced(_)), "the tag-only edit did not sync after restart");
        check(offline_engine.call(|c| c.unsynced()) == 0, "the tag-only queue drained");
        drop(live);
        let remote_tag_only = service.get().expect("GET tag-only").expect("tag-only revision");
        check(
            remote_tag_only.note_tags.iter().any(|t| t.note_id == "offline-note" && t.tag_name == "restart-tag"),
            "the tag-only edit reached the service after restart",
        );
        println!("soak offline_reconnect PASS");

        let journal_dir = o.root.join("journal-recovery");
        {
            let e = Engine::open(&journal_dir).expect("open journal store");
            e.op(Op::Create { id: "journal-note".into(), at: 1.0, folder: Folder::Inbox });
            e.op(Op::Replace { id: "journal-note".into(), at: 2.0, content: "durable before torn tail".into() });
            e.flush();
            std::mem::forget(e); // crash: no clean shutdown or compaction
        }
        OpenOptions::new().append(true).open(journal_dir.join("journal-0")).expect("journal").write_all(b"torn").expect("write torn tail");
        let loaded = journal::Disk::open(&journal_dir).expect("reopen journal store");
        check(
            loaded.state.get("journal-note").is_some_and(|n| n.content == "durable before torn tail"),
            "the torn tail was truncated and the durable prefix replayed",
        );
        check(
            std::fs::metadata(journal_dir.join("journal-0")).expect("journal metadata").len() == loaded.disk.journal_len,
            "the torn bytes were cut from the journal",
        );
        println!("soak journal_truncate PASS");
    }

    bench_queries(&a, remote0.notes.len());
    check(a.call(|c| c.unsynced()) == 0, "the final store is synced");
    println!("SOAK PASS");
}
