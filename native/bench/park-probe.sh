#!/usr/bin/env bash
# Where does the resident window sit after hide and after show? Usage: park-probe.sh <release-dir>
set -u
bin=$1
d=${OMACATCH_BENCH_DIR:-$HOME/scratch/omacatch-bench}
mkdir -p "$d"
export OMACATCH_STATE_DIR=$d/state OMACATCH_CONFIG_DIR=$d/config
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)} WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-wayland-1}
export HYPRLAND_INSTANCE_SIGNATURE=${HYPRLAND_INSTANCE_SIGNATURE:-$(ls "$XDG_RUNTIME_DIR/hypr" | head -1)}
"$bin/omacatch-app" >"$d/app.log" 2>&1 &
app=$!
sleep 1.5
where() { hyprctl -j clients | python3 -c "import json,sys; [print('$1', c['workspace']['name'], 'mapped' if c['mapped'] else 'unmapped', 'hidden' if c['hidden'] else 'shown') for c in json.load(sys.stdin) if c['pid']==$app]"; }
where shown
"$bin/omacatch" --hide; sleep 0.5; where after-hide
"$bin/omacatch" --wait; sleep 0.5; where after-show
kill "$app"; wait "$app" 2>/dev/null
cat "$d/app.log" | tail -5
