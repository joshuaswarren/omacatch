#!/bin/bash
# User-local install: python package, desktop entries, icon, Hyprland snippets.
# For a system-wide package use packaging/PKGBUILD instead.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"

python3 -m pip install --user "$ROOT"

install -Dm644 "$ROOT/data/com.omarchy.Omacatch.desktop" \
    "$HOME/.local/share/applications/com.omarchy.Omacatch.desktop"
install -Dm644 "$ROOT/data/com.omarchy.Omacatch.Capture.desktop" \
    "$HOME/.local/share/applications/com.omarchy.Omacatch.Capture.desktop"
install -Dm644 "$ROOT/assets/omacatch.svg" \
    "$HOME/.local/share/icons/hicolor/scalable/apps/com.omarchy.Omacatch.svg"

install -Dm644 "$ROOT/packaging/hypr/omacatch-bind.conf" \
    "$HOME/.config/hypr/omacatch-bind.conf"
install -Dm644 "$ROOT/packaging/hypr/omacatch-float.conf" \
    "$HOME/.config/hypr/omacatch-float.conf"

cat <<'EOF'
Installed Omacatch for this user. Enable the key bindings and the floating
capture rule from your Hyprland config:

  source = ~/.config/hypr/omacatch-bind.conf
  source = ~/.config/hypr/omacatch-float.conf

SUPER+CTRL+N opens the floating capture window; SUPER+CTRL+P the main window.
Both keys are free in Omarchy's current defaults; the snippets install opt-in.
EOF
