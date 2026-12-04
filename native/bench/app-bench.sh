#!/usr/bin/env bash
# Cold start and warm wake of the real app on the live Wayland session, with a scratch store and
# config in $OMACATCH_BENCH_DIR (never the user's notes). Usage: app-bench.sh <release-dir> [runs]
set -euo pipefail
bin=$1 runs=${2:-10}
scratch=${OMACATCH_BENCH_DIR:-$HOME/scratch/omacatch-bench}
mkdir -p "$scratch"
export OMACATCH_STATE_DIR=$scratch/state OMACATCH_CONFIG_DIR=$scratch/config
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)} WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-wayland-1}
sock=$XDG_RUNTIME_DIR/omacatch/omacatch.sock

echo "# cold: launcher exec -> app -> first painted frame, then exit ($runs runs)"
for _ in $(seq "$runs"); do
  OMACATCH_BENCH_EXIT=1 "$bin/omacatch" 2>/dev/null | tr '\n' ' '
  echo
done

echo "# warm: resident app hidden, launcher -> socket -> present -> painted frame ($runs runs)"
"$bin/omacatch-app" >/dev/null 2>&1 &
app=$!
for _ in $(seq 100); do [[ -S $sock ]] && break; sleep 0.05; done
sleep 1
for _ in $(seq "$runs"); do
  "$bin/omacatch" --hide
  sleep 0.5
  "$bin/omacatch" --wait
  sleep 0.3
done
kill "$app"
wait "$app" 2>/dev/null || true
