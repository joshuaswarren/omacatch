//! The tailnet sync client and its background thread.
//!
//! Wire contract (unchanged): `GET /v1/sync` and `POST /v1/sync` with `Authorization: Bearer
//! <token>`; the token file's first line is read per request. GET sends `If-None-Match` with
//! the last `ETag`, so an unchanged service answers 304 and nothing is parsed or merged.
//!
//! Timing (as the Python app): a push goes out 2 s after the first unpushed edit, a pull runs
//! every 5 s, and a failed request stays queued behind exponential backoff. The thread only does
//! HTTP and JSON; exporting and merging run on the store thread.

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use crate::config::SyncConfig;
use crate::engine::{Core, Engine};
use crate::sync::{self, Bundle, Summary};

pub const PUSH_AFTER: Duration = Duration::from_secs(2);
pub const PULL_EVERY: Duration = Duration::from_secs(5);
/// Sync events handed to the UI; when the queue is full only the background worker waits.
pub const EVENT_QUEUE: usize = 8;
const TICK: Duration = Duration::from_millis(100);
const RETRY_INITIAL: Duration = Duration::from_millis(250);
const RETRY_MAX: Duration = Duration::from_secs(30);
const MAX_BODY: u64 = 512 << 20;

/// Sync timing, injectable so tests do not wait on production intervals.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Timings {
    pub push_after: Duration,
    pub pull_every: Duration,
    pub retry_initial: Duration,
    pub retry_max: Duration,
    pub tick: Duration,
}

impl Default for Timings {
    fn default() -> Self {
        Timings {
            push_after: PUSH_AFTER,
            pull_every: PULL_EVERY,
            retry_initial: RETRY_INITIAL,
            retry_max: RETRY_MAX,
            tick: TICK,
        }
    }
}

impl Timings {
    /// Delay after `failures` consecutive failures: exponential to `retry_max`.
    pub fn retry_delay(&self, failures: u32) -> Duration {
        let mut delay = self.retry_initial.min(self.retry_max);
        for _ in 1..failures {
            delay = delay.saturating_mul(2).min(self.retry_max);
        }
        delay
    }
}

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
        Client {
            cfg,
            agent,
            etag: None,
        }
    }

    fn url(&self) -> String {
        format!("{}/v1/sync", self.cfg.url.trim_end_matches('/'))
    }

    fn token(&self) -> Result<String, String> {
        let raw = std::fs::read_to_string(&self.cfg.token_file)
            .map_err(|e| format!("token file: {e}"))?;
        Ok(raw.lines().next().unwrap_or("").trim().to_string())
    }

    /// `Ok(None)` when the service answers 304 (nothing new since the last bundle seen).
    pub fn get(&mut self) -> Result<Option<Bundle>, String> {
        let mut req = self
            .agent
            .get(self.url())
            .header("Authorization", format!("Bearer {}", self.token()?));
        if let Some(tag) = &self.etag {
            req = req.header("If-None-Match", tag.as_str());
        }
        let mut resp = req.call().map_err(|e| e.to_string())?;
        match resp.status().as_u16() {
            304 => Ok(None),
            200 => {
                let etag = resp
                    .headers()
                    .get("ETag")
                    .and_then(|v| v.to_str().ok())
                    .map(String::from);
                let body = resp
                    .body_mut()
                    .with_config()
                    .limit(MAX_BODY)
                    .read_to_vec()
                    .map_err(|e| e.to_string())?;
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
                let etag = resp
                    .headers()
                    .get("ETag")
                    .and_then(|v| v.to_str().ok())
                    .map(String::from);
                let body = resp
                    .body_mut()
                    .with_config()
                    .limit(MAX_BODY)
                    .read_to_vec()
                    .map_err(|e| e.to_string())?;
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
    pub fn start(
        engine: Arc<Engine>,
        cfg: SyncConfig,
        on_event: impl Fn(Event) + Send + 'static,
    ) -> Syncer {
        Self::start_with(engine, cfg, Timings::default(), on_event)
    }

    /// Start with explicit timing. Tests use short intervals; callers get the same state machine.
    pub fn start_with(
        engine: Arc<Engine>,
        cfg: SyncConfig,
        timings: Timings,
        on_event: impl Fn(Event) + Send + 'static,
    ) -> Syncer {
        let stop = Arc::new(AtomicBool::new(false));
        let flag = stop.clone();
        let thread = std::thread::Builder::new()
            .name("omacatch-sync".into())
            .spawn(move || run(engine, Client::new(cfg), stop, timings, on_event))
            .expect("spawn the sync thread");
        Syncer {
            stop: flag,
            thread: Some(thread),
        }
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

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Work {
    Push,
    Pull,
}

struct Retry {
    timings: Timings,
    failures: u32,
    next_at: Option<Instant>,
    work: Work,
}

impl Retry {
    fn new(timings: Timings) -> Retry {
        Retry {
            timings,
            failures: 0,
            next_at: None,
            work: Work::Pull,
        }
    }

    fn fail(&mut self, work: Work, now: Instant) {
        self.failures = self.failures.saturating_add(1);
        self.work = work;
        self.next_at = Some(now + self.timings.retry_delay(self.failures));
    }

    fn succeed(&mut self) {
        self.failures = 0;
        self.next_at = None;
    }

    fn ready(&self, now: Instant) -> bool {
        self.next_at.is_none_or(|at| now >= at)
    }
}

fn has_unsynced(engine: &Engine) -> bool {
    engine.call(|c: &mut Core| c.unsynced() > 0)
}

fn run(
    engine: Arc<Engine>,
    mut client: Client,
    stop: Arc<AtomicBool>,
    timings: Timings,
    on_event: impl Fn(Event),
) {
    let mut pushed_edits = engine.counters.edits.load(Ordering::Relaxed);
    let mut pending_since = has_unsynced(&engine).then(Instant::now);
    let mut last_success: Option<Instant> = None;
    let mut retry = Retry::new(timings);
    while !stop.load(Ordering::Relaxed) {
        std::thread::sleep(timings.tick);
        let now = Instant::now();
        let edits = engine.counters.edits.load(Ordering::Relaxed);
        if edits != pushed_edits && pending_since.is_none() {
            pending_since = Some(now);
        }
        if !retry.ready(now) {
            continue;
        }
        let pull_due = last_success.is_none_or(|t| now.duration_since(t) >= timings.pull_every);
        let push_due = pending_since.is_some_and(|t| now.duration_since(t) >= timings.push_after)
            || (pull_due && pending_since.is_some());
        let work = if push_due {
            Some(Work::Push)
        } else if retry.failures > 0 {
            match retry.work {
                Work::Push => pending_since.map(|_| Work::Push),
                Work::Pull => Some(Work::Pull),
            }
        } else if pull_due {
            Some(Work::Pull)
        } else {
            None
        };
        match work {
            Some(Work::Push) => {
                let (bundle, sent, at_edits) = engine.call(|c| {
                    let (b, sent) = sync::export(c);
                    (b, sent, c.counters.edits.load(Ordering::Relaxed))
                });
                match client.post(&bundle) {
                    Ok(merged) => {
                        let sum = engine.call(move |c| sync::merge(c, &merged, &sent));
                        retry.succeed();
                        pushed_edits = at_edits;
                        pending_since = (engine.counters.edits.load(Ordering::Relaxed)
                            != pushed_edits)
                            .then(Instant::now);
                        last_success = Some(Instant::now());
                        on_event(Event::Synced(sum));
                    }
                    Err(e) => {
                        retry.fail(Work::Push, Instant::now());
                        on_event(Event::Offline(e));
                    }
                }
            }
            Some(Work::Pull) => match client.get() {
                Ok(None) => {
                    retry.succeed();
                    last_success = Some(Instant::now());
                    on_event(Event::Unchanged);
                }
                Ok(Some(remote)) => {
                    let sum = engine.call(move |c| sync::merge(c, &remote, &[]));
                    retry.succeed();
                    last_success = Some(Instant::now());
                    on_event(Event::Synced(sum));
                }
                Err(e) => {
                    retry.fail(Work::Pull, Instant::now());
                    on_event(Event::Offline(e));
                }
            },
            None => {}
        }
    }
}

/// The status line for a sync event; `waiting` is how many notes have edits not yet synced.
pub fn describe(event: &Event, waiting: usize) -> String {
    match event {
        Event::Synced(s) if s.conflicted > 0 => "synced, conflict kept as a copy".into(),
        Event::Synced(_) | Event::Unchanged => "synced".into(),
        Event::Offline(_) if waiting == 0 => "sync service unreachable, retrying".into(),
        Event::Offline(_) if waiting == 1 => "offline, 1 note waiting to sync".into(),
        Event::Offline(_) => format!("offline, {waiting} notes waiting to sync"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn offline_says_what_is_waiting() {
        let off = Event::Offline("connection refused".into());
        assert_eq!(describe(&off, 0), "sync service unreachable, retrying");
        assert_eq!(describe(&off, 1), "offline, 1 note waiting to sync");
        assert_eq!(describe(&off, 3), "offline, 3 notes waiting to sync");
        assert_eq!(describe(&Event::Unchanged, 3), "synced");
        let conflict = Event::Synced(Summary { created: 0, updated: 1, conflicted: 1, open_changed: false });
        assert_eq!(describe(&conflict, 0), "synced, conflict kept as a copy");
    }

    #[test]
    fn retry_backoff_doubles_to_its_cap() {
        let t = Timings {
            retry_initial: Duration::from_millis(10),
            retry_max: Duration::from_millis(45),
            ..Default::default()
        };
        assert_eq!(t.retry_delay(1), Duration::from_millis(10));
        assert_eq!(t.retry_delay(2), Duration::from_millis(20));
        assert_eq!(t.retry_delay(3), Duration::from_millis(40));
        assert_eq!(t.retry_delay(4), Duration::from_millis(45));
        assert_eq!(t.retry_delay(99), Duration::from_millis(45));
    }
}
