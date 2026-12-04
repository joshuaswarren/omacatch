#!/usr/bin/env bash
# Startup stage offsets per GSK renderer (scratch store). Usage: trace.sh <release-dir> [runs]
set -u
bin=$1 runs=${2:-3}
d=${OMACATCH_BENCH_DIR:-$HOME/scratch/omacatch-bench}
mkdir -p "$d"
export OMACATCH_STATE_DIR=$d/state OMACATCH_CONFIG_DIR=$d/config
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)} WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-wayland-1}
for r in default gl cairo; do
  echo "== GSK_RENDERER=$r"
  for _ in $(seq "$runs"); do
    if [ "$r" = default ]; then unset GSK_RENDERER; else export GSK_RENDERER=$r; fi
    OMACATCH_TRACE=1 OMACATCH_BENCH_EXIT=1 "$bin/omacatch" 2>&1 | grep -E "^(trace|cold)" | sed 's/ ms//' | awk '{printf "%s=%s ", $2, $3}'
    echo
  done
done
