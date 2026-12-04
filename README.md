# Omacatch

An instant-capture notepad for Omarchy. Every keystroke you type is committed
to disk before you can lose it. Kill the process, pull the power, reboot the
kernel mid-sentence: nothing is lost. That guarantee is the product; everything
else is convenience.

I built it because quick capture tools treat the buffer as volatile and save on
close. Omacatch inverts that: the SQLite database in WAL mode with
`synchronous=FULL` is the buffer. There is no save button and no debounce.

## What it does

- Type-to-capture window (`SUPER + CTRL + N`), floating and focused, that is
  always one keystroke from a durable note.
- A main window for browsing, tagging, workspaces, and full-text search.
- Per-note version history you can restore.
- Action engine with template, shell, clipboard, and URL steps plus a Python
  sandbox for scripted automation (Milestone 4).
- Self-hosted sync to your own devices over your own network (Milestone 5).
- An iOS companion (separate repo) with widgets and a share extension.

## Install (Arch / Omarchy)

```sh
# from this repo
./packaging/install.sh
```

Or build the package:

```sh
makepkg -f
sudo pacman -U omacatch-*.pkg.tar.zst
```

Then source the key bindings from your Hyprland config:

```ini
source = /usr/share/omacatch/hypr/omacatch-bind.conf
source = /usr/share/omacatch/hypr/omacatch-float.conf
```

For instant wake — the launcher or hotkey raises the window with no Python
start — enable the resident service:

```sh
systemctl --user enable --now omacatch.service
```

The service holds the app resident and hides the window on close instead of
exiting. The desktop file and binds talk to it over D-Bus; without the unit
they still work — activation starts the service on first press — but that
first press is a cold start.

## Keys

| Key | Action |
|---|---|
| `SUPER + CTRL + N` | floating quick-capture window |
| `SUPER + CTRL + P` | main window |
| `j` / `k` | navigate notes |
| `Enter` | open note |
| `Esc` | back / dismiss / save-and-close capture |
| `/` | focus search |
| `Ctrl+N` | new note |
| `Ctrl+P` | toggle the live Markdown preview split |
| `Ctrl+H` | version history for the open note |
| `Ctrl+S` | save the current filter as a workspace |
| `Ctrl+1..9` | apply the Nth saved workspace |
| `Ctrl+Enter` | run the selected action on the open note |
| `Ctrl+K` | quick-switcher: fuzzy-jump to notes, tags, workspaces, actions |
| `f` | flag note |
| `e` | archive note |
| `Delete` | trash note |
| `?` | cheat sheet |

Both global keys are free in Omarchy's current defaults (verified against the
upstream bindings); the snippets install opt-in and touch nothing else.

## Actions

An action is a named sequence of steps — clipboard, file export, open URL,
shell, Python script (both with a safe timeout), and archive/trash/tag
effects — with templates (`[[title]]`, `[[body]]`, `[[line|1]]`, `[[date]]`,
`[[tags]]`). Every run lands in a persisted run log with per-step results.

## URL scheme

```
omacatch://create?text=...        # ||clipboard|| reads the Wayland clipboard
omacatch://open
omacatch://append?id=...&text=...
omacatch://prepend?id=...&text=...
omacatch://search?query=...
omacatch://runAction?id=...&text=...
```

## Live tailnet sync

With a sync service running (user systemd unit `omacatch-sync.service`, e.g.
on a tailnet host at port 8791), the desktop syncs automatically: a push is
debounced 2 s after each local save, a pull runs every 5 s, and everything
merges through the same conflict-copy engine as the offline bundles — a
keystroke is never dropped, online or off. Enable it in
`~/.config/omacatch/config.json`:

```json
{"sync": {"url": "http://comms-broker:8791",
          "token_file": "~/.config/omacatch/sync-token"}}
```

API contract (both apps speak exactly this):

- `GET /v1/sync` — header `Authorization: Bearer <token>`; answers `200` with
  the current merged omacatch-sync/1 bundle JSON (`revision` field inside),
  `X-Revision: <n>` and `ETag: "rev-<n>"`; `If-None-Match: "rev-<n>"` answers
  `304`. Missing/wrong token: `401`.
- `POST /v1/sync` — same header, body = the client's omacatch-sync/1 bundle;
  the service merges (deterministic LWW, conflict copies preserved), bumps
  the revision, persists atomically, and answers `200` with the merged
  bundle (`revision` inside), `X-Revision`, and `X-Merge-Created/-Updated/-
  Conflicted` counts. Bad body: `400`.
- Offline: the desktop keeps working and retries on the next cycle.

The same token file pattern as main-status: the token lives in a file, read
per request, never in the repo.

## Sync (local-first)

The whole store exports to ONE atomic JSON file (`omacatch-sync.json`) in a
directory you control — Syncthing folder, Tailscale share, git checkout.
`omacatch sync --dir ~/Sync/omacatch` merges the remote bundle with
deterministic last-writer-wins (newest modified wins; ties break on id) and
never drops a divergent side: the loser becomes a conflict-copy note titled
`title (conflict <stamp>)`. Tags and workspaces merge additively.

```sh
omacatch sync --dir ~/Sync/omacatch
```

## Action bundles

```sh
omacatch actions init-pack    # install the built-in starter pack (idempotent)
omacatch actions export ~/actions.json
omacatch actions import ~/actions.json
```

The starter pack: Copy, Copy Title And Body, Save To Obsidian Vault,
Append To Daily Note, Open URL, Run Shell, Run Python. Shell and Python
steps only run interactively — actions triggered by an omacatch:// link are
restricted to the non-code steps, and note content reaches code steps via
stdin and OMACATCH_* environment variables, never inside the command string.

## Cold start

`omacatch-capture` opens the floating capture window; the store-open and
note-create critical path is gated by CI at < 100 ms (measured median on the
dev box: ~10-25 ms).

## CLI

```sh
omacatch add -              # note from stdin
omacatch add --from-clipboard
omacatch list --folder inbox
omacatch search "query"
omacatch capture            # open the capture window
omacatch open               # open the main window
```

## The persistence contract

One transaction per keystroke against SQLite in WAL mode with
`synchronous=FULL`. CI kills the writer with SIGKILL after every 100
keystrokes across a 10,000-keystroke run and asserts zero dropped characters
on every relaunch. `tools/bench_commit.py` fails the build if the p99 commit
latency exceeds 2 ms.

## Development

```sh
pip install -e .[dev]
pytest -q
python tools/check_brand.py   # brand-hygiene gate, also runs in CI
```

## License

MIT. See LICENSE.
