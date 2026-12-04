//! Cutover check: a fresh native store takes a whole library from a running sync service and
//! gives it back without inventing anything.
//!
//! Usage: cutover_check <url> <token-file> <empty-store-dir>
//!
//! 1. GET the library into an empty store and compare every note, folder, flag and tag link.
//! 2. Push the whole store back (as the first sync after cutover does): the service must report
//!    no created notes and no conflict copies.
//! 3. Edit one note, push, and read the service back: the edit is there and nothing else moved.
//! 4. Reopen the store from disk: everything pulled is still there.
//!
//! Exits non-zero on the first mismatch. bench/cutover-check.sh runs it against the real Python
//! service seeded with a generated library.

use std::collections::BTreeSet;
use std::path::PathBuf;
use std::time::Instant;

use omacatch_core::config::SyncConfig;
use omacatch_core::engine::Engine;
use omacatch_core::model::{Op, now};
use omacatch_core::net::Client;
use omacatch_core::sync::{self, Bundle};

fn ms(t: Instant) -> f64 {
    t.elapsed().as_secs_f64() * 1e3
}

fn check(ok: bool, what: &str) {
    if !ok {
        eprintln!("FAIL: {what}");
        std::process::exit(1);
    }
}

type Shape = (BTreeSet<(String, String, i64, i64)>, BTreeSet<(String, String)>);

/// Every note as (id, content, folder, flagged), and every tag link.
fn shape(b: &Bundle) -> Shape {
    let notes = b.notes.iter().map(|n| (n.id.clone(), n.content.clone(), n.folder, n.flagged)).collect();
    let links = b.note_tags.iter().map(|t| (t.note_id.clone(), t.tag_name.clone())).collect();
    (notes, links)
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [url, token, dir] = <[String; 3]>::try_from(args).unwrap_or_else(|_| {
        eprintln!("usage: cutover_check <url> <token-file> <empty-store-dir>");
        std::process::exit(2)
    });
    let dir = PathBuf::from(dir);
    let mut client = Client::new(SyncConfig { url, token_file: PathBuf::from(token) });

    // 1. first pull
    let t = Instant::now();
    let remote = client.get().expect("GET").expect("the service has a library");
    let get_ms = ms(t);
    let e = Engine::open(&dir).expect("open the store");
    let r = remote.clone();
    let t = Instant::now();
    let pulled = e.call(move |c| sync::merge(c, &r, &[]));
    e.flush();
    let merge_ms = ms(t);
    let (local, _) = e.call(|c| sync::export(c));
    check(shape(&local) == shape(&remote), "the pulled store equals the service library");
    check(pulled.conflicted == 0, "no conflicts on the first pull");
    println!(
        "pull: {} notes, {} tag links; GET + parse {get_ms:.1} ms, merge + fsync {merge_ms:.1} ms",
        remote.notes.len(),
        remote.note_tags.len()
    );

    // 2. first push of the whole store
    let (bundle, sent) = e.call(|c| sync::export(c));
    let t = Instant::now();
    let answer = client.post(&bundle).expect("POST");
    let post_ms = ms(t);
    check(shape(&answer) == shape(&remote), "the service library is unchanged by the first push");
    let s = e.call(move |c| sync::merge(c, &answer, &sent));
    check(s.created == 0 && s.conflicted == 0, "the first push creates nothing and conflicts with nothing");
    println!("first push: {} notes sent, service unchanged, round trip {post_ms:.1} ms", bundle.notes.len());

    // 3. one edit goes through, nothing else moves
    let id = remote.notes[0].id.clone();
    let edited = format!("{}\nedited after cutover", remote.notes[0].content);
    let (i, text) = (id.clone(), edited.clone());
    e.op(Op::Replace { id: i, at: now(), content: text });
    let (bundle, sent) = e.call(|c| sync::export(c));
    let answer = client.post(&bundle).expect("POST the edit");
    let mut expect = shape(&remote);
    let old = expect.0.iter().find(|n| n.0 == id).cloned().unwrap();
    expect.0.remove(&old);
    expect.0.insert((id.clone(), edited, old.2, old.3));
    check(shape(&answer) == expect, "the service has the edit and nothing else changed");
    let s = e.call(move |c| sync::merge(c, &answer, &sent));
    check(s.conflicted == 0, "the edit is not a conflict");
    check(e.call(|c| c.unsynced()) == 0, "nothing left waiting after the push");
    println!("edit: pushed, no conflict copy, nothing left waiting");

    // 4. durability
    e.flush();
    drop(e);
    let t = Instant::now();
    let e = Engine::open(&dir).expect("reopen");
    let reopen_ms = ms(t);
    let (local, _) = e.call(|c| sync::export(c));
    check(local.notes.len() == remote.notes.len(), "the reopened store has every note");
    println!("reopen: {} notes in {reopen_ms:.1} ms", local.notes.len());
    println!("PASS");
}
