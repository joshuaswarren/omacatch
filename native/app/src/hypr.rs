//! Hide and show without unmapping, on Hyprland.
//!
//! Unmapping a window and mapping it again costs a compositor configure round trip and a fresh
//! first frame (8 to 12 ms measured, sometimes 150 ms). Instead the window is parked on a
//! special workspace: it stays mapped with its last frame, and showing it is a move to the
//! active workspace plus a focus, which Hyprland does on its next frame. Everything goes over
//! Hyprland's request socket; no `hyprctl` process is started.
//!
//! Two compositor details decide whether a park really hides the window:
//! * Hyprland's Lua `hl.dsp.window.move` — the only dispatch dialect a Lua-config compositor
//!   accepts over IPC — reads `follow`, not `silent`. A `silent = true` key is dropped, so the
//!   move runs non-silent and *shows* the special workspace: the window stays on screen while
//!   the socket still answers "ok". park() sends `follow = false`.
//! * A special workspace a monitor is showing hides nothing, and "ok" only means the
//!   dispatcher ran. park() therefore re-queries the window's workspace after the move
//!   instead of trusting the reply.

use std::io::{Read, Write};
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::time::Duration;

pub const PARK: &str = "special:omacatch";

/// Socket round-trips run inside `close-request` on the UI thread; bound them so a wedged
/// compositor cannot freeze the window mid-hide.
const IO_TIMEOUT: Duration = Duration::from_millis(500);

pub struct Hypr {
    socket: PathBuf,
}

/// This process's toplevel as Hyprland sees it.
pub struct Window {
    pub address: String,
    pub workspace: String,
}

impl Hypr {
    /// `None` outside Hyprland (the app then hides by unmapping).
    pub fn detect() -> Option<Hypr> {
        let runtime = PathBuf::from(std::env::var_os("XDG_RUNTIME_DIR")?).join("hypr");
        let sig = match std::env::var_os("HYPRLAND_INSTANCE_SIGNATURE") {
            Some(s) => s,
            None => {
                let mut dirs = std::fs::read_dir(&runtime).ok()?.filter_map(|e| e.ok()).map(|e| e.file_name());
                let first = dirs.next()?;
                if dirs.next().is_some() {
                    return None; // several instances and no signature: do not guess
                }
                first
            }
        };
        let socket = runtime.join(sig).join(".socket.sock");
        socket.exists().then_some(Hypr { socket })
    }

    pub fn request(&self, cmd: &str) -> std::io::Result<String> {
        let mut s = UnixStream::connect(&self.socket)?;
        s.set_read_timeout(Some(IO_TIMEOUT))?;
        s.set_write_timeout(Some(IO_TIMEOUT))?;
        s.write_all(cmd.as_bytes())?;
        let mut out = String::new();
        s.read_to_string(&mut out)?;
        Ok(out)
    }

    /// This process's toplevel: its Hyprland address and the workspace it sits on.
    pub fn own_window(&self) -> Option<Window> {
        let clients: serde_json::Value = serde_json::from_str(&self.request("j/clients").ok()?).ok()?;
        let pid = std::process::id() as u64;
        clients.as_array()?.iter().find(|c| c["pid"].as_u64() == Some(pid)).map(|c| Window {
            address: c["address"].as_str().unwrap_or_default().into(),
            workspace: c["workspace"]["name"].as_str().unwrap_or_default().into(),
        })
    }

    /// The workspace a window sits on right now (the address may be stale after a remap).
    pub fn workspace_of(&self, address: &str) -> Option<String> {
        let clients: serde_json::Value = serde_json::from_str(&self.request("j/clients").ok()?).ok()?;
        clients
            .as_array()?
            .iter()
            .find(|c| c["address"].as_str() == Some(address))
            .and_then(|c| c["workspace"]["name"].as_str())
            .map(String::from)
    }

    /// True while a monitor shows special workspace `ws`: moving a window there
    /// hides nothing, so a park caller should unmap instead.
    pub fn special_shown(&self, ws: &str) -> bool {
        let Ok(r) = self.request("j/monitors") else { return false };
        let Ok(ms) = serde_json::from_str::<serde_json::Value>(&r) else { return false };
        ms.as_array().is_some_and(|ms| ms.iter().any(|m| m["specialWorkspace"]["name"].as_str() == Some(ws)))
    }

    /// One dispatch, in Hyprland's Lua form (0.55+; the only form a Lua-config
    /// compositor accepts over IPC), falling back to the classic form.
    fn dispatch(&self, lua: &str, classic: &str) -> bool {
        match self.request(&format!("dispatch {lua}")) {
            Ok(r) if r.trim() == "ok" => true,
            _ => self.request(&format!("dispatch {classic}")).is_ok_and(|r| r.trim() == "ok"),
        }
    }

    /// Move the window onto the parked workspace and prove it got there: "ok" only
    /// means the dispatcher ran — a shown `special:omacatch` or a stale address can
    /// leave the window on screen, so the live workspace name decides.
    pub fn park(&self, address: &str) -> bool {
        self.dispatch(
            &format!("hl.dsp.window.move({{ workspace = \"{PARK}\", window = \"address:{address}\", follow = false }})"),
            &format!("movetoworkspacesilent {PARK},address:{address}"),
        );
        self.workspace_of(address).as_deref() == Some(PARK)
    }

    /// Bring the parked window to the active workspace (`e+0`) and focus it.
    pub fn unpark(&self, address: &str) -> bool {
        self.dispatch(
            &format!("hl.dsp.window.move({{ workspace = \"e+0\", window = \"address:{address}\", follow = false }})"),
            &format!("movetoworkspacesilent e+0,address:{address}"),
        ) && self.dispatch(
            &format!("hl.dsp.focus({{ window = \"address:{address}\" }})"),
            &format!("focuswindow address:{address}"),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::net::UnixListener;
    use std::sync::mpsc;
    use std::thread;
    use std::time::Instant;

    /// A stand-in Hyprland request socket: records each request and replies via `reply`.
    /// The server thread exits when the returned sender is dropped.
    fn fake_hypr(reply: impl Fn(&str) -> String + Send + 'static) -> (Hypr, mpsc::Receiver<String>, mpsc::Sender<()>) {
        let dir = std::env::temp_dir().join(format!("omc-hypr-{}-{}", std::process::id(), unique()));
        std::fs::create_dir_all(&dir).unwrap();
        let sock = dir.join(".socket.sock");
        let listener = UnixListener::bind(&sock).unwrap();
        listener.set_nonblocking(true).unwrap();
        let (tx, rx) = mpsc::channel::<String>();
        let (done, stop) = mpsc::channel::<()>();
        thread::spawn(move || {
            let mut buf = [0u8; 65536];
            loop {
                match listener.accept() {
                    Ok((mut s, _)) => {
                        let n = s.read(&mut buf).unwrap_or(0);
                        let req = String::from_utf8_lossy(&buf[..n]).into_owned();
                        let response = reply(&req);
                        let _ = tx.send(req);
                        let _ = s.write_all(response.as_bytes());
                    }
                    Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                        if stop.try_recv() != Err(mpsc::TryRecvError::Empty) {
                            return;
                        }
                        thread::sleep(Duration::from_millis(1));
                    }
                    Err(_) => return,
                }
            }
        });
        (Hypr { socket: sock }, rx, done)
    }

    fn unique() -> u64 {
        use std::sync::atomic::{AtomicU64, Ordering};
        static N: AtomicU64 = AtomicU64::new(0);
        N.fetch_add(1, Ordering::Relaxed) + now_nanos()
    }

    fn now_nanos() -> u64 {
        std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos() as u64
    }

    fn clients_on(workspace: &str) -> String {
        format!(
            r#"[{{"pid":{},"address":"0xabc","workspace":{{"id":-98,"name":"{workspace}"}}}}]"#,
            std::process::id()
        )
    }

    #[test]
    fn park_moves_without_following() {
        // Regression for the M5 Max stuck window: the Lua dispatch must carry
        // `follow = false`. Hyprland drops a `silent` key, which turns the park
        // into a non-silent move that SHOWS special:omacatch — the window stays
        // on screen while the socket still answers "ok".
        let (h, rx, _done) = fake_hypr(|req| {
            if req == "j/clients" {
                clients_on(PARK)
            } else {
                "ok".into()
            }
        });
        assert!(h.park("0xabc"));
        let lua = rx.recv().unwrap();
        assert!(lua.contains("follow = false"), "the lua move must follow=false: {lua}");
        assert!(!lua.contains("silent"), "Hyprland drops a `silent` key: {lua}");
        assert!(lua.contains("special:omacatch") && lua.contains("address:0xabc"), "{lua}");
    }

    #[test]
    fn park_falls_back_to_classic_dispatch() {
        // A hyprlang-config compositor has no Lua dispatch: the request errors
        // and the classic dispatcher must be sent instead.
        let (h, rx, _done) = fake_hypr(|req| {
            if req.starts_with("dispatch hl.") {
                "syntax error".into()
            } else if req == "j/clients" {
                clients_on(PARK)
            } else {
                "ok".into()
            }
        });
        assert!(h.park("0xabc"));
        assert!(rx.recv().unwrap().starts_with("dispatch hl.dsp.window.move"));
        assert_eq!(rx.recv().unwrap(), "dispatch movetoworkspacesilent special:omacatch,address:0xabc");
    }

    #[test]
    fn park_is_false_when_the_window_stays_visible() {
        // "ok" only means the dispatcher ran. A shown special workspace (or a
        // stale address) leaves the window on screen — park must say false so
        // the caller unmaps instead.
        let (h, _rx, _done) = fake_hypr(|req| {
            if req == "j/clients" {
                clients_on("1")
            } else {
                "ok".into()
            }
        });
        assert!(!h.park("0xabc"), "an 'ok' that left the window visible is not parked");
    }

    #[test]
    fn park_is_false_when_the_window_is_gone() {
        let (h, _rx, _done) = fake_hypr(|req| if req == "j/clients" { "[]".into() } else { "ok".into() });
        assert!(!h.park("0xabc"));
    }

    #[test]
    fn own_window_returns_address_and_workspace() {
        let (h, _rx, _done) = fake_hypr(|req| {
            if req == "j/clients" {
                format!(
                    r#"[{{"pid":1,"address":"0x1","workspace":{{"id":1,"name":"1"}}}},{{"pid":{},"address":"0xabc","workspace":{{"id":-98,"name":"special:omacatch"}}}}]"#,
                    std::process::id()
                )
            } else {
                "ok".into()
            }
        });
        let w = h.own_window().unwrap();
        assert_eq!(w.address, "0xabc");
        assert_eq!(w.workspace, PARK);
    }

    #[test]
    fn special_shown_reads_monitors() {
        let (h, _rx, _done) = fake_hypr(|req| {
            if req == "j/monitors" {
                r#"[{"id":0,"specialWorkspace":{"id":-98,"name":"special:omacatch"}},{"id":1,"specialWorkspace":{"id":-1,"name":""}}]"#.into()
            } else {
                "ok".into()
            }
        });
        assert!(h.special_shown(PARK));
        assert!(!h.special_shown("special:other"));
    }

    #[test]
    fn a_dead_socket_fails_fast() {
        // The socket path exists but nobody listens: park must fail, not hang —
        // the caller hides by unmapping instead.
        let dir = std::env::temp_dir().join(format!("omc-hypr-dead-{}", unique()));
        std::fs::create_dir_all(&dir).unwrap();
        let sock = dir.join(".socket.sock");
        std::fs::write(&sock, b"").unwrap();
        let h = Hypr { socket: sock };
        let t0 = Instant::now();
        assert!(!h.park("0xabc"));
        assert!(t0.elapsed() < Duration::from_secs(2));
    }
}
