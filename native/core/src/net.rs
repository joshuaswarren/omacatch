//! The tailnet sync client and its background thread.
//!
//! Wire contract (unchanged): `GET /v1/sync` and `POST /v1/sync` with `Authorization: Bearer
//! <token>`; the token file's first line is read per request. GET sends `If-None-Match` with
//! the last `ETag`, so an unchanged service answers 304 and nothing is parsed or merged.
//!
//! Timing (as the Python app): a push goes out 2 s after the first unpushed edit, a pull runs
//! every 5 s, and a failed push stays pending and retries. The thread only does HTTP and JSON;
//! exporting and merging run on the store thread.

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use crate::config::SyncConfig;
use crate::engine::Engine;
use crate::sync::{self, Bundle, Summary};

pub const PUSH_AFTER: Duration = Duration::from_secs(2);
pub const PULL_EVERY: Duration = Duration::from_secs(5);
const TICK: Duration = Duration::from_millis(100);
const MAX_BODY: u64 = 512 << 20;

#[derive(Debug, Clone, PartialEq)]
pub enum Event {
    Synced(Summary),
    Unchanged,
    Offline(String),
}

pub struct Client {
    cfg: SyncConfig,
    agent: ureq::Agent,
    etag: Option<String>,
}

impl Client {
    pub fn new(cfg: SyncConfig) -> Self {
        let agent = ureq::Agent::config_builder()
            .http_status_as_error(false)
            .timeout_global(Some(Duration::from_secs(10)))
            .build()
            .into();
        Client { cfg, agent, etag: None }
    }

    fn url(&self) -> String {
        format!("{}/v1/sync", self.cfg.url)
    }

    fn token(&self) -> Result<String, String> {
        let raw = std::fs::read_to_string(&self.cfg.token_file).map_err(|e| format!("token file: {e}"))?;
        Ok(raw.lines().next().unwrap_or("").trim().to_string())
    }

    /// `Ok(None)` when the service answers 304 (nothing new since the last bundle seen).
    pub fn get(&mut self) -> Result<Option<Bundle>, String> {
        let mut req = self.agent.get(self.url()).header("Authorization", format!("Bearer {}", self.token()?));
        if let Some(tag) = &self.etag {
            req = req.header("If-None-Match", tag.as_str());
        }
        let mut resp = req.call().map_err(|e| e.to_string())?;
        match resp.status().as_u16() {
            304 => Ok(None),
            200 => {
                let etag = resp.headers().get("ETag").and_then(|v| v.to_str().ok()).map(String::from);
                let body = resp.body_mut().with_config().limit(MAX_BODY).read_to_vec().map_err(|e| e.to_string())?;
                let bundle = serde_json::from_slice(&body).map_err(|e| e.to_string())?;
                self.etag = etag;
                Ok(Some(bundle))
            }
            s => Err(format!("GET answered {s}")),
        }
    }

    pub fn post(&mut self, bundle: &Bundle) -> Result<Bundle, String> {
        let body = serde_json::to_vec(bundle).map_err(|e| e.to_string())?;
        let mut resp = self
            .agent
            .post(self.url())
            .header("Authorization", format!("Bearer {}", self.token()?))
            .header("Content-Type", "application/json")
            .send(&body[..])
            .map_err(|e| e.to_string())?;
        match resp.status().as_u16() {
            200 => {
                let etag = resp.headers().get("ETag").and_then(|v| v.to_str().ok()).map(String::from);
                let body = resp.body_mut().with_config().limit(MAX_BODY).read_to_vec().map_err(|e| e.to_string())?;
                let merged = serde_json::from_slice(&body).map_err(|e| e.to_string())?;
                self.etag = etag;
                Ok(merged)
            }
            s => Err(format!("POST answered {s}")),
        }
    }
}

/// The background sync loop. Dropping it stops the thread.
pub struct Syncer {
    stop: Arc<AtomicBool>,
    thread: Option<JoinHandle<()>>,
}

impl Syncer {
    pub fn start(engine: Arc<Engine>, cfg: SyncConfig, on_event: impl Fn(Event) + Send + 'static) -> Syncer {
        let stop = Arc::new(AtomicBool::new(false));
        let flag = stop.clone();
        let thread = std::thread::Builder::new()
            .name("omacatch-sync".into())
            .spawn(move || run(engine, Client::new(cfg), flag, on_event))
            .expect("spawn the sync thread");
        Syncer { stop, thread: Some(thread) }
    }
}

impl Drop for Syncer {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
        if let Some(t) = self.thread.take() {
            let _ = t.join();
        }
    }
}

fn run(engine: Arc<Engine>, mut client: Client, stop: Arc<AtomicBool>, on_event: impl Fn(Event)) {
    let mut pushed_edits = engine.counters.edits.load(Ordering::Relaxed);
    let mut dirty_since: Option<Instant> = None;
    let mut last_pull: Option<Instant> = None;
    while !stop.load(Ordering::Relaxed) {
        std::thread::sleep(TICK);
        let edits = engine.counters.edits.load(Ordering::Relaxed);
        if edits != pushed_edits && dirty_since.is_none() {
            dirty_since = Some(Instant::now());
        }
        let pull_due = last_pull.is_none_or(|t| t.elapsed() >= PULL_EVERY);
        let push_due = dirty_since.is_some_and(|t| t.elapsed() >= PUSH_AFTER) || (pull_due && dirty_since.is_some());
        if push_due {
            let (bundle, sent, at_edits) = engine.call(|c| {
                let (b, sent) = sync::export(c);
                (b, sent, c.counters.edits.load(Ordering::Relaxed))
            });
            match client.post(&bundle) {
                Ok(merged) => {
                    let sum = engine.call(move |c| sync::merge(c, &merged, &sent));
                    // Edits typed during the request, and notes the merge created, push next time.
                    pushed_edits = at_edits;
                    if engine.counters.edits.load(Ordering::Relaxed) == pushed_edits {
                        dirty_since = None;
                    } else {
                        dirty_since = Some(Instant::now());
                    }
                    last_pull = Some(Instant::now());
                    on_event(Event::Synced(sum));
                }
                Err(e) => {
                    dirty_since = Some(Instant::now());
                    last_pull = Some(Instant::now());
                    on_event(Event::Offline(e));
                }
            }
            continue;
        }
        if pull_due {
            last_pull = Some(Instant::now());
            match client.get() {
                Ok(None) => on_event(Event::Unchanged),
                Ok(Some(remote)) => {
                    let sum = engine.call(move |c| sync::merge(c, &remote, &[]));
                    on_event(Event::Synced(sum));
                }
                Err(e) => on_event(Event::Offline(e)),
            }
        }
    }
}
