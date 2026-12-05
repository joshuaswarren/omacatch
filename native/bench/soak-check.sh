#!/usr/bin/env bash
# Native end-to-end soak against the real Python sync service on loopback.
# The service and every store live under mktemp; a live service or store is never touched.
# Usage: bash bench/soak-check.sh [--notes N] [--self-test] [--skip-scenarios] (from native/)
set -u

notes=10000
skip_scenarios=0
while [ $# -gt 0 ]; do
  case "$1" in
    --notes)
      [ $# -ge 2 ] || { echo "usage: $0 [--notes N] [--self-test] [--skip-scenarios]" >&2; exit 2; }
      notes=$2
      shift 2
      ;;
    --self-test)
      notes=64
      shift
      ;;
    --skip-scenarios)
      skip_scenarios=1
      shift
      ;;
    -h|--help)
      echo "usage: $0 [--notes N] [--self-test] [--skip-scenarios]"
      exit 0
      ;;
    *)
      echo "usage: $0 [--notes N] [--self-test] [--skip-scenarios]" >&2
      exit 2
      ;;
  esac
done

here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
port=$((20000 + RANDOM % 20000))
printf 'soak-check-token\n' >"$tmp/token"
python3 "$here/seed-sync-state.py" "$tmp/state.json" "$notes"
python3 "$here/../../server/omacatch_sync.py" --token-file "$tmp/token" --state "$tmp/state.json" --port "$port" >"$tmp/server.log" 2>&1 &
server=$!
ready=0
for _ in $(seq 50); do
  if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
    ready=1
    break
  fi
  sleep 0.1
done
if [ "$ready" -ne 1 ]; then
  cat "$tmp/server.log" >&2
  kill "$server" 2>/dev/null || true
  exit 1
fi
args=("http://127.0.0.1:$port" "$tmp/token" "$tmp" --notes "$notes")
if [ "$skip_scenarios" -eq 1 ]; then
  args+=(--skip-scenarios)
fi
cargo run --release -q -p omacatch-core --example soak_check -- "${args[@]}"
status=$?
if [ "$status" -ne 0 ]; then
  echo "--- sync service log ---" >&2
  cat "$tmp/server.log" >&2
fi
kill "$server" 2>/dev/null || true
wait "$server" 2>/dev/null || true
exit "$status"
