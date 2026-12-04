#!/usr/bin/env bash
# The app's UI test on an isolated GTK Broadway display, so it never touches the live session.
# Usage: bash bench/ui-test.sh   (from native/)
set -u
port=$((8000 + RANDOM % 1000)) disp=$((RANDOM % 50 + 50))
tmp=$(mktemp -d)
# broadwayd and the test meet on a socket in XDG_RUNTIME_DIR
export XDG_RUNTIME_DIR=$tmp
gtk4-broadwayd --port "$port" ":$disp" >"$tmp/broadwayd.log" 2>&1 &
broadway=$!
sleep 0.5
GDK_BACKEND=broadway BROADWAY_DISPLAY=":$disp" OMACATCH_UNMAP=1 OMACATCH_CONFIG_DIR="$tmp" \
  OMACATCH_THEME_FILE="$tmp/none.toml" \
  cargo test --release -p omacatch -- --test-threads=1
status=$?
kill "$broadway"
exit $status
