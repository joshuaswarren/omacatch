//! `omacatch`: wake the resident app, or start it. Standard library only, so the exec-to-request
//! path loads no GUI libraries.
//!
//!   omacatch            show the window (launch-to-type)
//!   omacatch --wait     show it and wait until the shown window has painted; prints the time
//!   omacatch --hide     hide the resident window (benchmarks)

use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::UnixStream;
use std::os::unix::process::CommandExt;
use std::time::Instant;

use omacatch_core::config;

fn main() {
    let t = Instant::now();
    let t0 = config::stamp_ns();
    let wait = std::env::args().any(|a| a == "--wait");
    if std::env::args().any(|a| a == "--hide") {
        if let Ok(mut s) = UnixStream::connect(config::socket_path()) {
            let _ = writeln!(s, "hide");
        }
        return;
    }
    match UnixStream::connect(config::socket_path()) {
        Ok(mut s) => {
            let _ = writeln!(s, "show {t0} {}", u8::from(wait));
            if wait {
                let mut line = String::new();
                let _ = BufReader::new(&s).read_line(&mut line);
                println!("wake_to_painted {:.3} ms ({})", t.elapsed().as_secs_f64() * 1e3, line.trim());
            }
        }
        Err(_) => {
            let app = std::env::current_exe().ok().and_then(|p| p.parent().map(|d| d.join("omacatch-app")));
            let app = app.filter(|p| p.exists()).unwrap_or_else(|| "omacatch-app".into());
            let err = std::process::Command::new(app).env("OMACATCH_T0", t0.to_string()).exec();
            eprintln!("omacatch: cannot start omacatch-app: {err}");
            std::process::exit(1);
        }
    }
}
