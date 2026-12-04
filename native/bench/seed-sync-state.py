#!/usr/bin/env python3
"""Write a sync-service state file holding a generated library, for the cutover check.

Usage: seed-sync-state.py <state.json> [notes]

Notes are 40 to 4000 chars of Markdown-ish text across the inbox, archive and trash, some
flagged, about a third tagged, with one workspace, so the bundle has the shape a long-used
Python install pushes.
"""
import json
import random
import sys
import uuid

path = sys.argv[1]
count = int(sys.argv[2]) if len(sys.argv) > 2 else 10000
rng = random.Random(7)
words = "alpha beta gamma delta lighting quote supplier order meeting sketch idea list follow up call invoice".split()
tags = ["work", "home", "wac", "blend", "ideas", "music", "health"]
notes, note_tags = [], []
for i in range(count):
    nid = uuid.UUID(int=rng.getrandbits(128)).hex
    body = " ".join(rng.choice(words) for _ in range(rng.randint(8, 700)))
    content = f"# Note {i} {rng.choice(words)}\n\n- [ ] {rng.choice(words)}\n{body}"[: rng.randint(40, 4000)]
    created = 1.7e9 + i * 60
    notes.append({
        "id": nid, "content": content, "flagged": int(rng.random() < 0.05), "flag_type": 0,
        "folder": rng.choices([0, 1, 2], [80, 15, 5])[0], "created": created,
        "modified": created + rng.randint(0, 86400), "accessed": created + 86400,
        "lat": None, "lon": None,
    })
    if rng.random() < 0.33:
        for name in rng.sample(tags, rng.randint(1, 2)):
            note_tags.append({"note_id": nid, "tag_name": name})
bundle = {
    "format": "omacatch-sync/1",
    "notes": notes,
    "tags": [{"id": uuid.UUID(int=i + 1).hex, "name": t} for i, t in enumerate(tags)],
    "note_tags": note_tags,
    "workspaces": [{"id": uuid.UUID(int=99).hex, "name": "desk", "spec": {"left": "inbox"}}],
}
with open(path, "w", encoding="utf-8") as f:
    json.dump({"revision": 1, "bundle": bundle}, f)
print(f"seeded {count} notes, {len(note_tags)} tag links")
