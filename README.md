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

The desktop entry registers the handler; the CLI also accepts a URL directly.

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
