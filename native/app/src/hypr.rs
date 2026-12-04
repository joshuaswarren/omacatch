//! Hide and show without unmapping, on Hyprland.
//!
//! Unmapping a window and mapping it again costs a compositor configure round trip and a fresh
//! first frame (8 to 12 ms measured, sometimes 150 ms). Instead the window is parked on a
//! special workspace: it stays mapped with its last frame, and showing it is a move to the
//! active workspace plus a focus, which Hyprland does on its next frame. Everything goes over
//! Hyprland's request socket; no `hyprctl` process is started.

use std::io::{Read, Write};
use std::os::unix::net::UnixStream;
use std::path::PathBuf;

pub const PARK: &str = "special:omacatch";

pub struct Hypr {
    socket: PathBuf,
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
        s.write_all(cmd.as_bytes())?;
        let mut out = String::new();
        s.read_to_string(&mut out)?;
        Ok(out)
    }

    /// The address of this process's toplevel, once Hyprland knows it.
    pub fn own_window(&self) -> Option<String> {
        let clients: serde_json::Value = serde_json::from_str(&self.request("j/clients").ok()?).ok()?;
        let pid = std::process::id() as u64;
        clients.as_array()?.iter().find(|c| c["pid"].as_u64() == Some(pid)).and_then(|c| c["address"].as_str()).map(String::from)
    }

    /// One dispatch, in Hyprland's Lua form (0.57+), falling back to the classic form.
    fn dispatch(&self, lua: &str, classic: &str) -> bool {
        match self.request(&format!("dispatch {lua}")) {
            Ok(r) if r.trim() == "ok" => true,
            _ => self.request(&format!("dispatch {classic}")).is_ok_and(|r| r.trim() == "ok"),
        }
    }

    pub fn park(&self, address: &str) -> bool {
        self.dispatch(
            &format!("hl.dsp.window.move({{ workspace = \"{PARK}\", window = \"address:{address}\", silent = true }})"),
            &format!("movetoworkspacesilent {PARK},address:{address}"),
        )
    }

    /// Bring the parked window to the active workspace (`e+0`) and focus it.
    pub fn unpark(&self, address: &str) -> bool {
        self.dispatch(
            &format!("hl.dsp.window.move({{ workspace = \"e+0\", window = \"address:{address}\", silent = true }})"),
            &format!("movetoworkspacesilent e+0,address:{address}"),
        ) && self.dispatch(
            &format!("hl.dsp.focus({{ window = \"address:{address}\" }})"),
            &format!("focuswindow address:{address}"),
        )
    }
}
