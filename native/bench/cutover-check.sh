#!/usr/bin/env bash
# Cutover check against the real Python sync service (server/omacatch_sync.py) on loopback,
# seeded with a generated library. Never touches a live service or store.
# Usage: bash bench/cutover-check.sh [notes]   (from native/)
set -u
notes=${1:-10000}
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
port=$((20000 + RANDOM % 20000))
printf 'cutover-check-token\n' >"$tmp/token"
python3 "$here/seed-sync-state.py" "$tmp/state.json" "$notes"
python3 "$here/../../server/omacatch_sync.py" --token-file "$tmp/token" --state "$tmp/state.json" --port "$port" >"$tmp/server.log" 2>&1 &
server=$!
for _ in $(seq 50); do
  (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null && break
  sleep 0.1
done
cargo run --release -q -p omacatch-core --example cutover_check -- "http://127.0.0.1:$port" "$tmp/token" "$tmp/store"
status=$?
kill "$server"
exit $status
