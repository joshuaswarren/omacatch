# Omaspool

An instant-capture notepad for Omarchy. Every keystroke you type is committed
to disk before you can lose it. Kill the process, pull the power, reboot the
kernel mid-sentence: nothing is lost. That guarantee is the product; everything
else is convenience.

I built it because quick capture tools treat the buffer as volatile and save on
close. Omaspool inverts that: the SQLite database in WAL mode with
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
sudo pacman -U omaspool-*.pkg.tar.zst
```

Then source the key bindings from your Hyprland config:

```ini
source = /usr/share/omaspool/hypr/omaspool-bind.conf
source = /usr/share/omaspool/hypr/omaspool-float.conf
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
| `f` | flag note |
| `e` | archive note |
| `Delete` | trash note |
| `?` | cheat sheet |

Both global keys are free in Omarchy's current defaults (verified against the
upstream bindings); the snippets install opt-in and touch nothing else.

## CLI

```sh
omaspool add -              # note from stdin
omaspool add --from-clipboard
omaspool list --folder inbox
omaspool search "query"
omaspool capture            # open the capture window
omaspool open               # open the main window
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
