"""omacatch CLI: add/list/search/open/capture without touching the mouse."""

from __future__ import annotations

import argparse
import sys

from .paths import db_path
from .store import INBOX, Store


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:]) if argv is None else list(argv)

    # Resident service mode: the systemd unit and the D-Bus activation file
    # launch the app this way; GApplication gets the flag back in argv.
    service = False
    if "--gapplication-service" in raw_argv:
        raw_argv.remove("--gapplication-service")
        service = True

    # omacatch:// URLs are handled BEFORE argparse: parse_args has required
    # subcommands and would SystemExit(2) on a bare URL argument.
    if raw_argv and raw_argv[0].startswith("omacatch://"):
        from . import urlhandler

        store = Store(db_path())
        try:
            print(urlhandler.apply(store, urlhandler.parse(raw_argv[0])))
            return 0
        finally:
            store.close()

    # Desktop launch with %u and no URL (menu entry): just open the window.
    if not raw_argv:
        raw_argv = ["open"]

    ap = argparse.ArgumentParser(prog="omacatch",
                                 description="instant capture with durable notes")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_add = sub.add_parser("add", help="create a note from stdin or a file")
    p_add.add_argument("file", nargs="?", default="-",
                       help="file to read ('-' = stdin)")
    p_add.add_argument("--from-clipboard", action="store_true",
                       help="take the note text from the Wayland clipboard")
    p_add.add_argument("--tags", nargs="*", default=[])

    p_list = sub.add_parser("list", help="list notes")
    p_list.add_argument("--folder", default="inbox",
                        choices=["inbox", "archive", "trash", "all"])
    p_list.add_argument("--tag")
    p_list.add_argument("--flagged", action="store_true")

    p_search = sub.add_parser("search", help="full-text search")
    p_search.add_argument("query")

    p_sync = sub.add_parser("sync", help="sync with a shared bundle file")
    p_sync.add_argument("--dir", required=True,
                        help="sync folder (Syncthing/Tailscale/git checkout)")

    p_act = sub.add_parser("actions", help="manage actions")
    p_act.add_argument("op", choices=["export", "import", "init-pack"])
    p_act.add_argument("file", nargs="?", help="bundle JSON for export/import")

    sub.add_parser("capture", help="open the floating capture window")
    sub.add_parser("open", help="open the main window")

    args = ap.parse_args(raw_argv)
    store = Store(db_path())
    try:
        if args.cmd == "sync":
            from . import sync as syncmod

            remote = syncmod.load_bundle_file(args.dir)
            if remote:
                summary = syncmod.merge_into(store, remote)
                print(f"created={summary['created']} updated={summary['updated']} "
                      f"conflict-copies={summary['conflicted']}")
            syncmod.export_bundle_file(store, args.dir)
            print(f"bundle written to {args.dir}")
            return 0
        if args.cmd == "actions":
            from . import bundles

            if args.op == "export":
                n = bundles.export_bundles(store, args.file)
                print(f"exported {n} actions to {args.file}")
            elif args.op == "import":
                n = bundles.import_bundles(store, args.file)
                print(f"imported {n} actions from {args.file}")
            else:
                n = bundles.init_starter_pack(store)
                print(f"starter pack: {n} new actions installed")
            return 0
        if args.cmd == "add":
            if args.from_clipboard:
                text = _read_clipboard()
            elif args.file == "-":
                text = sys.stdin.read()
            else:
                with open(args.file) as f:
                    text = f.read()
            note_id = store.create_note(text.strip())
            for tag in args.tags:
                store.add_tag(note_id, tag)
            print(note_id)
        elif args.cmd == "list":
            folder = {"inbox": INBOX, "archive": 1, "trash": 2, "all": None}[args.folder]
            rows = store.list_notes(folder=folder, flagged=True if args.flagged else None,
                                    tag=args.tag)
            for note in rows:
                first = (note["content"] or "").strip().splitlines()
                title = first[0][:70] if first else "(empty)"
                print(f"{note['id']}  {title}")
        elif args.cmd == "search":
            for note in store.search(args.query):
                first = (note["content"] or "").strip().splitlines()
                title = first[0][:70] if first else "(empty)"
                print(f"{note['id']}  {title}")
        elif args.cmd == "capture":
            from .capture import run_capture
            return run_capture()
        elif args.cmd == "open":
            from .window import run_main
            return run_main(service=service)
        return 0
    finally:
        store.close()


def _read_clipboard() -> str:
    import subprocess

    out = subprocess.run(["wl-paste", "--no-newline"], capture_output=True,
                         text=True, check=False)
    return out.stdout


if __name__ == "__main__":
    raise SystemExit(main())
