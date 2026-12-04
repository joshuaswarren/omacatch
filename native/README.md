# Omacatch native (Rust + GTK4 + libadwaita)

Milestone R1 of the native rewrite: the note engine, tailnet sync, the resident window,
launch-to-type and the benchmark harness. It runs beside the Python app and shares nothing
with it on disk. Its store lives in `~/.local/state/omacatch/store/`.

## Layout

| Crate / binary | What it is |
|---|---|
| `core` (`omacatch_core`) | The engine, with no GUI dependency: model, journal, search index, launch rules, config, sync. |
| `core` `omacatch-bench` | Engine benchmark over a generated 10k-note corpus. |
| `app` `omacatch` | The launcher, standard library only (4 shared libraries). It wakes the resident app over a unix socket and starts it if none is running. |
| `app` `omacatch-app` | The resident GTK4 + libadwaita window. |
| `bench/app-bench.sh`, `bench/trace.sh` | Cold start, warm wake and startup-stage timing on the live Wayland session, with a scratch store. |

## Design

**Notes live in memory, on one store thread.** No other thread touches them. The UI sends
operations and requests over a queue and gets answers back through channels, so the UI thread
never does disk I/O and never waits on the engine.

**Every change is an `Op`, journaled before it counts.** A keystroke is one `Splice` (char
offset, chars deleted, text inserted), never the whole document.
- The store thread applies each op in memory and hands the encoded records to the journal
  writer thread.
- The writer writes everything queued with one `write` and one `fdatasync` (group commit), then
  wakes anyone waiting for durability.
- Nothing waits on a timer, so a lone keystroke is on disk one fsync after it arrives.
- Reads (note text, lists, searches) answer from memory and never queue behind an fsync.

**On disk** (`journal.rs`) every record is framed as `len`, `crc32`, payload.
- `snapshot` holds a generation header G and one `Put` per note, newest-accessed first.
- `journal-G` holds every op since that snapshot.
- Compaction runs once the journal passes 8 MB, and on clean exit. It writes snapshot G+1 (tmp,
  fsync, rename, fsync the directory), starts `journal-G+1`, then removes `journal-G`. A crash at
  any point replays exactly one consistent pair.
- On open, a torn or corrupt tail record is cut off, so everything before it survives. Tests
  cover a torn tail, a flipped bit, every op type and a compaction mid-session.

**Search** (`index.rs`) is an in-memory word-prefix index.
- Words are lowercase alphanumeric runs, interned once.
- Each word keeps its sorted note slots and each note its word ids.
- A query term matches any word it prefixes, and all terms must match (AND, combined with
  bitsets).
- An edited note is only marked dirty. It is re-tokenized when a search needs it, or when the
  store thread is idle, so typing never pays for indexing.

**Launch-to-type** (`launch.rs`, `Core::launch`) uses the same rules and stored values as the
Python app (`ui.new_note_after_seconds`; -1 or "never" means Never). Within the window, the last
active note reopens with the cursor at the end. Outside it, never-typed notes are dropped and a
fresh note opens.

**Resident app.**
- An advisory lock in `$XDG_RUNTIME_DIR/omacatch/` keeps one instance.
- Closing the window hides it, and the process stays.
- The launcher writes `show` to `omacatch.sock`. A wake costs a socket write and a `present()`,
  not a process start.

**Sync** (`sync.rs`, `net.rs`) keeps the omacatch-sync/1 contract unchanged: `GET`/`POST /v1/sync`
with `Authorization: Bearer` from `sync.token_file`, read per request.
- GET sends `If-None-Match` with the last `ETag`, so an unchanged service answers 304 and nothing
  is parsed or merged.
- A push goes out 2 s after the first unpushed edit, and a pull runs every 5 s.
- The merge keeps newest-wins and conflict copies, but uses per-note watermarks: a side that has
  not moved past the last shared version is stale, not in conflict. The service's echo of this
  client's own push is therefore never a conflict, unlike the content-only merge.
- Each pushed row carries `base` (its watermark) for the service fast-forward in
  joshuaswarren/omacatch#7. Services without that change ignore the field.

**Theme.** `colors.toml` tokens become `@define-color` CSS (Tokyo Night when there is no theme
file). File monitors re-apply the CSS the moment the theme changes, and `mode` switches
libadwaita between dark and light. Font family, size, line height and column width come from
`config.json`'s `ui` section.

## Native install and cutover

`tools/install-native.sh` builds `native/` in release mode and installs a user-local native
layout:

- `~/.local/lib/omacatch/omacatch` and `omacatch-app` are the real binaries.
- `~/.local/bin/omacatch` is a symlink to the launcher; the Python launcher is kept as
  `omacatch-python` when one was installed.
- `~/.config/systemd/user/omacatch-native.service` runs `omacatch-app` on
  `graphical-session.target` with the Wayland environment it needs.
- `~/.config/hypr/omacatch-native.conf` binds `SUPER+CTRL+N` and `SUPER+CTRL+P` to the native
  launcher and assigns the resident window to `special:omacatch` for the R2 parked wake.
- Python-era user units, D-Bus activation files, desktop entries and generated Hypr snippets
  are moved to `*.python-bak`, then replaced so no stale `gapplication` path remains active.

Run:

```sh
tools/install-native.sh
```

Use `--no-start` to install without enabling `omacatch-native.service`, `--skip-build --from
DIR` to install already-built binaries, or `--dry-run` to inspect the cutover. For a pacman
package use `packaging/PKGBUILD.native`; it builds only the Rust workspace, installs the same
binary/service/Hyprland layout under `/usr`, and conflicts with the Python package.

## Numbers (jw16: M1 Max, Arch Linux ARM, GTK 4.24.2, libadwaita 1.10, Hyprland; 2026-12-04)

Engine: `TMPDIR=$HOME/scratch/omacatch-bench target/release/omacatch-bench 10000 2000`, run on a
generated corpus of 10,000 notes (12.5 MB).

| Measure | Result |
|---|---|
| Store load, snapshot only | 7.04 ms |
| Store load, journal only (worst case) | 8.17 ms |
| Keystroke, cost to the UI thread (enqueue) | p50 1.0 µs, p99 4.3 µs |
| Keystroke to durable (fsynced) | p50 120 µs, p99 159 µs, max 0.60 ms |
| 200-keystroke burst to durable | 0.32 ms, 1 fsync |
| Note switch (fetch text) | p50 4.7 µs, p99 5.3 µs |
| List of 200 | p50 42 µs, p99 66 µs |
| Search, 10k notes, two prefix terms | p50 377 µs, p99 452 µs |
| Search right after an edit | p50 61 µs, p99 291 µs |
| First search (index catch-up from cold) | 75 ms |
| Sync export + JSON (14.3 MB) | 10.4 ms |
| Sync parse + unchanged merge | 9.4 ms |

App: `bash bench/app-bench.sh target/release 10`, with a scratch store.

| Measure | Result |
|---|---|
| Cold: launcher exec to first painted frame | 140 to 155 ms (default GSK renderer) |
| Cold, `GSK_RENDERER=cairo` | 77 to 89 ms |
| Warm wake: request to first painted frame | 8.5 to 11.7 ms (8 of 10 runs), 151 to 154 ms (2 of 10 runs) |
| Warm wake, the app's own share | socket + queue 50 to 120 µs, `present()` 360 to 730 µs, note ready about 450 µs |

Where cold start goes (`bench/trace.sh`):
- exec to `main`: about 14 ms of dynamic linking (the app links 115 shared libraries; the launcher links 4).
- GTK + libadwaita startup: about 40 ms.
- Building the window: 2 ms.
- First frame with the default renderer: about 85 ms.

The store load runs in parallel with GTK startup and was always finished before the window
needed it.

Where warm wake goes: the app's work is under 1 ms. The rest is the hidden window being mapped
again, with the compositor's configure round trip and the next vblank. The 150 ms outliers
happen with the default renderer, not with cairo.

## Not done in R1

- Note list, search UI, tags, archive and trash, the command palette and Markdown styling.
  Their engine pieces and costs are above.
- Hiding without unmapping. A next-step candidate is keeping the window mapped on a Hyprland
  special workspace, so a wake is a compositor switch with no remap.
- Measurement on Omarchy x86_64.
- Packaging and key bindings.

## Build and test

```sh
cargo build --release          # needs gtk4 >= 4.14 and libadwaita >= 1.6 development files
cargo test -p omacatch-core
target/release/omacatch        # wakes or starts the resident app
```
