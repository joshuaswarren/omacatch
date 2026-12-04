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
install -Dm644 "$ROOT/data/com.omarchy.Omacatch.service" \
    "$HOME/.local/share/dbus-1/services/com.omarchy.Omacatch.service"
install -Dm644 "$ROOT/assets/omacatch.svg" \
    "$HOME/.local/share/icons/hicolor/scalable/apps/com.omarchy.Omacatch.svg"

install -Dm644 "$ROOT/packaging/hypr/omacatch-bind.conf" \
    "$HOME/.config/hypr/omacatch-bind.conf"
install -Dm644 "$ROOT/packaging/hypr/omacatch-float.conf" \
    "$HOME/.config/hypr/omacatch-float.conf"

# Resident service: user-local installs launch omacatch from ~/.local/bin.
install -Dm644 "$ROOT/packaging/systemd/omacatch.service" \
    "$HOME/.config/systemd/user/omacatch.service"
sed -i "s|ExecStart=/usr/bin/omacatch|ExecStart=$HOME/.local/bin/omacatch|" \
    "$HOME/.config/systemd/user/omacatch.service"
systemctl --user daemon-reload 2>/dev/null || true

cat <<'EOF'
Installed Omacatch for this user. Enable the key bindings and the floating
capture rule from your Hyprland config:

  source = ~/.config/hypr/omacatch-bind.conf
  source = ~/.config/hypr/omacatch-float.conf

SUPER+CTRL+N opens the floating capture window; SUPER+CTRL+P the main window.
Both keys are free in Omarchy's current defaults; the snippets install opt-in.

For instant wake (window raises with no Python start), run the resident
service once per session:

  systemctl --user enable --now omacatch.service

Without it the binds still work — D-Bus activation starts the service on
first press — but that first press is a cold start.
EOF
