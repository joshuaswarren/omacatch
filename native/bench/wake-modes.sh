#!/usr/bin/env bash
# Compositor-side wake latency for parked (Hyprland special workspace) vs unmapped hiding.
# Usage: wake-modes.sh <release-dir> [runs]
set -u
bin=$1 runs=${2:-10}
here=$(cd "$(dirname "$0")" && pwd)
d=${OMACATCH_BENCH_DIR:-$HOME/scratch/omacatch-bench}
mkdir -p "$d"
export OMACATCH_STATE_DIR=$d/state OMACATCH_CONFIG_DIR=$d/config
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)} WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-wayland-1}
export HYPRLAND_INSTANCE_SIGNATURE=${HYPRLAND_INSTANCE_SIGNATURE:-$(ls "$XDG_RUNTIME_DIR/hypr" | head -1)}
for mode in park unmap; do
  echo "== $mode"
  if [ "$mode" = unmap ]; then export OMACATCH_UNMAP=1; else unset OMACATCH_UNMAP; fi
  "$bin/omacatch-app" >/dev/null 2>&1 &
  app=$!
  sleep 1.5
  python3 "$here/wake-compositor.py" "$bin" "$runs"
  kill "$app"
  wait "$app" 2>/dev/null
done
