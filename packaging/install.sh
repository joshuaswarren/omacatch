#!/bin/bash
# User-local install: python package, desktop entries, icon, Hyprland snippets.
# For a system-wide package use packaging/PKGBUILD instead.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"

python3 -m pip install --user "$ROOT"

install -Dm644 "$ROOT/data/com.omarchy.Omaspool.desktop" \
    "$HOME/.local/share/applications/com.omarchy.Omaspool.desktop"
install -Dm644 "$ROOT/data/com.omarchy.Omaspool.Capture.desktop" \
    "$HOME/.local/share/applications/com.omarchy.Omaspool.Capture.desktop"
install -Dm644 "$ROOT/assets/omaspool.svg" \
    "$HOME/.local/share/icons/hicolor/scalable/apps/com.omarchy.Omaspool.svg"

install -Dm644 "$ROOT/packaging/hypr/omaspool-bind.conf" \
    "$HOME/.config/hypr/omaspool-bind.conf"
install -Dm644 "$ROOT/packaging/hypr/omaspool-float.conf" \
    "$HOME/.config/hypr/omaspool-float.conf"

cat <<'EOF'
Installed Omaspool for this user. Enable the key bindings and the floating
capture rule from your Hyprland config:

  source = ~/.config/hypr/omaspool-bind.conf
  source = ~/.config/hypr/omaspool-float.conf

SUPER+CTRL+N opens the floating capture window; SUPER+CTRL+P the main window.
Both keys are free in Omarchy's current defaults; the snippets install opt-in.
EOF
