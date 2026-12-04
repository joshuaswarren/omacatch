//! Engine benchmark: `omacatch-bench [notes] [keystrokes]` (defaults 10000, 2000).
//! Builds a scratch store under $TMPDIR, prints one `name value unit` line per measurement.

use std::time::Instant;

use omacatch_core::engine::Engine;
use omacatch_core::model::{Folder, Op, new_id, now};
use omacatch_core::sync;

struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0
    }
    fn below(&mut self, n: usize) -> usize {
        (self.next() % n as u64) as usize
    }
}

fn word(rng: &mut Rng) -> String {
    const SYL: [&str; 16] = ["ka", "lo", "mi", "ten", "ra", "sho", "vi", "na", "gre", "pu", "dal", "or", "fen", "zi", "bra", "que"];
    (0..1 + rng.below(3)).map(|_| SYL[rng.below(SYL.len())]).collect()
}

fn pct(mut v: Vec<f64>, p: f64) -> f64 {
    v.sort_by(f64::total_cmp);
    v[((v.len() - 1) as f64 * p).round() as usize]
}

fn report(name: &str, samples_us: Vec<f64>) {
    println!("{name}_p50 {:.1} us", pct(samples_us.clone(), 0.50));
    println!("{name}_p99 {:.1} us", pct(samples_us.clone(), 0.99));
    println!("{name}_max {:.1} us", pct(samples_us, 1.0));
}

fn main() {
    let args: Vec<usize> = std::env::args().skip(1).filter_map(|a| a.parse().ok()).collect();
    let notes = args.first().copied().unwrap_or(10_000);
    let keys = args.get(1).copied().unwrap_or(2_000);
    let dir = std::env::temp_dir().join(format!("omacatch-bench-{}", new_id()));
    let mut rng = Rng(0x9e37_79b9_7f4a_7c15);
    let vocab: Vec<String> = (0..20_000).map(|_| word(&mut rng)).collect();

    // corpus
    let ids: Vec<String> = {
        let e = Engine::open(&dir).unwrap();
        let mut ids = Vec::with_capacity(notes);
        let mut bytes = 0;
        for i in 0..notes {
            let id = new_id();
            let n = 30 + rng.below(370);
            let text: Vec<&str> = (0..n).map(|_| vocab[rng.below(vocab.len())].as_str()).collect();
            let content = text.join(" ");
            bytes += content.len();
            e.op(Op::Create { id: id.clone(), at: i as f64, folder: Folder::Inbox });
            e.op(Op::Replace { id: id.clone(), at: 1e9 + i as f64, content });
            ids.push(id);
        }
        e.flush();
        println!("corpus_notes {notes} notes");
        println!("corpus_bytes {:.1} MB", bytes as f64 / 1e6);
        ids
    };

    // load: journal only (worst case), then after compaction (the normal case)
    let t = Instant::now();
    let e = Engine::open(&dir).unwrap();
    let journal_load = t.elapsed().as_secs_f64() * 1e3;
    drop(e); // clean shutdown compacts into a snapshot
    let t = Instant::now();
    let e = Engine::open(&dir).unwrap();
    println!("load_journal_only {journal_load:.2} ms");
    println!("load_snapshot {:.2} ms", t.elapsed().as_secs_f64() * 1e3);
    let t = Instant::now();
    let peek = omacatch_core::journal::peek_latest(&dir).map(|n| n.id);
    println!("peek_latest {:.1} us ({})", t.elapsed().as_secs_f64() * 1e6, if peek.is_some() { "found" } else { "none" });

    // launch decision
    let t = Instant::now();
    let launched = e.call(|c| c.launch(Some(60)));
    println!("launch_call {:.1} us", t.elapsed().as_secs_f64() * 1e6);

    // keystrokes: enqueue cost (what the UI thread pays) and enqueue-to-durable
    let mut enqueue = Vec::with_capacity(keys);
    let mut durable = Vec::with_capacity(keys);
    for i in 0..keys {
        let t = Instant::now();
        e.op(Op::Splice { id: launched.id.clone(), at: now(), pos: i as u32, del: 0, text: "x".into() });
        enqueue.push(t.elapsed().as_secs_f64() * 1e6);
        e.barrier().recv().unwrap();
        durable.push(t.elapsed().as_secs_f64() * 1e6);
    }
    report("keystroke_enqueue", enqueue);
    report("keystroke_to_durable", durable);

    // burst: 200 keystrokes queued at once (fast typing / paste), group commit
    let fs0 = e.counters.fsyncs.load(std::sync::atomic::Ordering::Relaxed);
    let t = Instant::now();
    for i in 0..200 {
        e.op(Op::Splice { id: launched.id.clone(), at: now(), pos: (keys + i) as u32, del: 0, text: "y".into() });
    }
    e.flush();
    println!("burst200_to_durable {:.2} ms", t.elapsed().as_secs_f64() * 1e3);
    println!("burst200_fsyncs {} fsyncs", e.counters.fsyncs.load(std::sync::atomic::Ordering::Relaxed) - fs0);

    // note switch: fetch another note's text (what opening a note costs)
    let mut switch = Vec::new();
    for _ in 0..2000 {
        let id = ids[rng.below(ids.len())].clone();
        let t = Instant::now();
        let text = e.call(move |c| c.note(&id).map(|n| n.content.clone()));
        switch.push(t.elapsed().as_secs_f64() * 1e6);
        assert!(text.is_some());
    }
    report("note_switch", switch);

    // list
    let mut list = Vec::new();
    for _ in 0..200 {
        let t = Instant::now();
        let rows = e.call(|c| c.list(Some(Folder::Inbox), 200));
        list.push(t.elapsed().as_secs_f64() * 1e6);
        assert_eq!(rows.len(), 200);
    }
    report("list200", list);

    // search: first query builds whatever the idle indexer has not, then steady state
    let t = Instant::now();
    let first = e.call(|c| c.search("zz", None, 50));
    println!("search_first {:.2} ms (includes index catch-up)", t.elapsed().as_secs_f64() * 1e3);
    drop(first);
    let mut search = Vec::new();
    let mut hits = 0;
    for _ in 0..1000 {
        let w = &vocab[rng.below(vocab.len())];
        let q = format!("{} {}", &w[..w.len().min(3)], &vocab[rng.below(vocab.len())][..2]);
        let t = Instant::now();
        hits += e.call(move |c| c.search(&q, None, 50).len());
        search.push(t.elapsed().as_secs_f64() * 1e6);
    }
    report("search_10k", search);
    println!("search_avg_hits {:.1} notes", hits as f64 / 1000.0);
    let mut typed_search = Vec::new();
    for i in 0..500 {
        e.op(Op::Splice { id: launched.id.clone(), at: now(), pos: 0, del: 0, text: "z".into() });
        let q = vocab[i % vocab.len()].clone();
        let t = Instant::now();
        e.call(move |c| c.search(&q, None, 50));
        typed_search.push(t.elapsed().as_secs_f64() * 1e6);
    }
    report("search_after_edit", typed_search);

    // sync: export + serialize, parse + merge of the same bundle (no changes)
    let t = Instant::now();
    let (bundle, _sent) = e.call(|c| sync::export(c));
    let json = serde_json::to_vec(&bundle).unwrap();
    println!("sync_export_serialize {:.2} ms ({:.1} MB)", t.elapsed().as_secs_f64() * 1e3, json.len() as f64 / 1e6);
    let t = Instant::now();
    let parsed: sync::Bundle = serde_json::from_slice(&json).unwrap();
    let sum = e.call(move |c| sync::merge(c, &parsed, &[]));
    println!("sync_parse_merge_unchanged {:.2} ms (changed={})", t.elapsed().as_secs_f64() * 1e3, sum.changed());

    drop(e);
    let _ = std::fs::remove_dir_all(&dir);
}
