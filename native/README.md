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
| `bench/wake-modes.sh` | Wake latency as Hyprland sees it (launcher exec to `activewindowv2`), parked vs unmapped. |
| `bench/ui-test.sh` | The app's UI test, on an isolated GTK Broadway display. |
| `bench/cutover-check.sh` | A fresh native store pulls a generated library from the real Python sync service on loopback, pushes it back and syncs one edit. |
| `bench/soak-check.sh` | Multi-device concurrent edits, conflict copies, Unicode tags/search, restart and offline queue recovery, torn journal replay, and 10k-note latency against the real sync service. |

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
- Closing the window (Escape or Ctrl+W) hides it, and the process stays.
- The launcher writes `show` to `omacatch.sock`. A wake costs a socket write and a `present()`,
  not a process start.
- On Hyprland, hiding parks the window on the special workspace `special:omacatch`, so it stays
  mapped with its last frame. A wake moves it to the active workspace and focuses it over
  Hyprland's request socket (no `hyprctl` process). Elsewhere, or with `OMACATCH_UNMAP=1`, hiding
  unmaps.

**The window.** Every list, search, tag and folder answer is computed on the store thread and
arrives over a channel; a newer list query's answer replaces an older one.
- Note list (Ctrl+1): search field (Ctrl+F) and Inbox / Archive / Trash views. While the list has
  focus, j/k move, Enter opens, f flags, e archives (or brings back to the inbox), Delete moves
  to the trash (in the trash view, back to the inbox).
- Tag pill bar above the text: Enter adds the typed tags (comma-separated), Tab completes from
  the tags in use, Backspace on the empty entry removes the last pill, clicking a pill removes it.
- Command palette (Ctrl+K): commands and note titles in one fuzzy list (`fuzzy.rs`, the same
  scoring as the Python switcher), drawn inside the window, so it adds no surface.
- Markdown styling (`markdown.rs`) uses the Python editor's grammar. The insert and delete
  handlers record which lines an edit touched, and only those lines are restyled, so a
  keystroke never re-lexes the note.

**Sync** (`sync.rs`, `net.rs`) keeps the omacatch-sync/1 contract unchanged: `GET`/`POST /v1/sync`
with `Authorization: Bearer` from `sync.token_file`, read per request.
- GET sends `If-None-Match` with the last `ETag`, so an unchanged service answers 304 and nothing
  is parsed or merged.
- A push goes out 2 s after the first unpushed edit, and a pull runs every 5 s.
- A failed request retries with exponential backoff. Pending edits stay queued locally until the
  service accepts them. A tag-only change keeps a durable `tag_dirty` mark because it does not
  move the note's `modified` watermark.
- The merge keeps newest-wins and conflict copies, but uses per-note watermarks: a side that has
  not moved past the last shared version is stale, not in conflict. The service's echo of this
  client's own push is therefore never a conflict, unlike the content-only merge.
- Each pushed row carries `base` (its watermark) for the service fast-forward in
  joshuaswarren/omacatch#7. Services without that change ignore the field.
- Sync events reach the UI through a bounded 8-entry channel. HTTP, JSON, export, and merge all
  stay off the UI thread.
- The status line says what sync last did. Offline, it counts the notes still waiting ("offline,
  3 notes waiting to sync") and the tooltip has the last error. Without a `sync` section it
  reads "local only". When a merge creates or changes notes, the list is redrawn.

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

Before cutover the installer checks the Python store read-only and refuses when a note has no
sync watermark or is newer than the version last synced. The native store pulls from the sync
service and does not read the Python database, so resolve those notes in the Python app first,
or pass `--allow-unsynced` to keep them only in the Python-era backup. The check runs once
before any file changes, then again after `omacatch.service` stops so a last committed write is
caught too.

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
| Warm wake, parked: launcher exec to Hyprland's `activewindowv2` | p50 0.82 ms, max 1.07 ms (12 runs) |
| Warm wake, unmapped (`OMACATCH_UNMAP=1`), same measure | p50 145.68 ms, max 822.23 ms (12 runs) |

Wake: `bash bench/wake-modes.sh target/release 12`. A parked window keeps its last frame, so
being the active window on screen is what the user waits for. Cold start was measured again with
the R2 window (list, tag bar, palette) and is unchanged: 142 to 165 ms.

Where cold start goes (`bench/trace.sh`):
- exec to `main`: about 14 ms of dynamic linking (the app links 115 shared libraries; the launcher links 4).
- GTK + libadwaita startup: about 40 ms.
- Building the window: 2 ms.
- First frame with the default renderer: about 85 ms.

The store load runs in parallel with GTK startup and was always finished before the window
needed it.

When the window is unmapped, a wake waits for the compositor to map it again, with a configure
round trip and the next vblank. Parking removes that wait.

## Cutover from the Python app

The native store does not read the Python app's SQLite file. On first start with the same
`config.json`, it pulls the whole library from the sync service. So before switching, the Python
app must have pushed everything; its status should read synced.

`bash bench/cutover-check.sh 10000` runs the real `server/omacatch_sync.py` on loopback, seeded
with 10,000 generated notes (4,942 tag links). A fresh native store then:
- pulls the library and matches every note, folder, flag and tag link. GET and parse took
  154.7 ms; merge and fsync took 131.8 ms.
- pushes it all back as its first sync. The service reported nothing created and no conflict
  copies; the round trip took 484.6 ms.
- syncs one edit, which arrives with no conflict copy and nothing else changed.
- reopens from disk with all 10,000 notes, in 11.9 ms.

Measured on omp-studio-local. With `base` removed from the export, the edit step fails as a
conflict copy, so the check catches a broken watermark.

Cold start is left alone. The app is resident, so a cold start happens once per login, and every
launch after that is a sub-millisecond wake. The cheapest known cut is `GSK_RENDERER=cairo`
(77 to 89 ms, from the R1 trace). It trades away GPU rendering for the whole session to save
about 60 ms once.

## Not done yet

- Cold start under 15 ms: it is 140 to 165 ms, mostly GTK startup and the first frame.
- A settings screen (the settings stay in `config.json`), workspaces, history and preview.
- Emptying the trash (notes in the trash stay there until moved back).
- Measurement on Omarchy x86_64.
- Packaging and key bindings.

## Build and test

```sh
cargo build --release          # needs gtk4 >= 4.14 and libadwaita >= 1.6 development files
cargo test -p omacatch-core
bash bench/ui-test.sh          # the window's own test, on a private Broadway display
bash bench/cutover-check.sh    # pull, push and edit against the real sync service on loopback
bash bench/soak-check.sh       # multi-device/offline/restart/journal soak against the real service
target/release/omacatch        # wakes or starts the resident app
```
