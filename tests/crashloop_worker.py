import os
import signal
import sys

"""Crash-loop worker: write `count` keystrokes then SIGKILL ourselves.

argv: db_path start count. Asserts the database already holds exactly
`start` characters, then commits one keystroke at a time and dies without
a clean exit on purpose.
"""

db, start, count = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from omaspool.store import Store

store = Store(db)
note_id = store.list_notes()[0]["id"]
current = len(store.get_note(note_id)["content"])
assert current == start, f"db holds {current}, expected {start}"
for i in range(count):
    store.save_content(note_id, "x" * (start + i + 1))
os.kill(os.getpid(), signal.SIGKILL)
