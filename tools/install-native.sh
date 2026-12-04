#!/usr/bin/env bash
# Install and cut over to the native Rust Omacatch binaries for one user.
# Defaults are user-local: ~/.local/bin/omacatch -> ~/.local/lib/omacatch/omacatch.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PREFIX="$HOME/.local"
SOURCE_DIR=""
BUILD=1
START=1
DRY_RUN=0
ALLOW_UNSYNCED=0
WARNED_UNSYNCED_COUNT=-1

usage() {
    cat <<'EOF'
Usage: tools/install-native.sh [options]

Build, install, and enable the native Rust resident Omacatch app.

Options:
  --from DIR       use already-built binaries from DIR (with --skip-build)
  --prefix DIR     install under DIR instead of ~/.local
  --skip-build     do not run cargo build --release --locked
  --no-start       install files and disable the Python service, but do not
                   enable or start omacatch-native.service
  --allow-unsynced continue even when Python-era notes have not reached sync
  --dry-run        print the actions without changing files
  -h, --help       show this help
EOF
}

while (($#)); do
    case "$1" in
        --from)
            SOURCE_DIR="${2:?--from needs a directory}"
            shift 2
            ;;
        --prefix)
            PREFIX="${2:?--prefix needs a directory}"
            shift 2
            ;;
        --skip-build)
            BUILD=0
            shift
            ;;
        --no-start)
            START=0
            shift
            ;;
        --allow-unsynced)
            ALLOW_UNSYNCED=1
            shift
            ;;
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "install-native: unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

PREFIX="${PREFIX%/}"
if [[ "$PREFIX" != /* ]]; then
    PREFIX="$PWD/$PREFIX"
fi
BIN_DIR="$PREFIX/bin"
LIBEXEC_DIR="$PREFIX/lib/omacatch"
SOURCE_DIR="${SOURCE_DIR:-$ROOT/native/target/release}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
SYSTEMD_DIR="$CONFIG_HOME/systemd/user"
HYPR_DIR="$CONFIG_HOME/hypr"
APP_DIR="$DATA_HOME/applications"
DBUS_DIR="$DATA_HOME/dbus-1/services"
ICON_DIR="$DATA_HOME/icons/hicolor/scalable/apps"

run() {
    if ((DRY_RUN)); then
        printf '+'
        printf ' %q' "$@"
        printf '\n'
    else
        "$@"
    fi
}

write_file() {
    local path="$1"
    if ((DRY_RUN)); then
        printf '+ write %s\n' "$path"
        cat >/dev/null
    else
        install -Dm644 /dev/stdin "$path"
    fi
}

backup_file() {
    local path="$1" dest="$2" i=1
    [[ -e "$path" || -L "$path" ]] || return 0
    while [[ -e "$dest" || -L "$dest" ]]; do
        dest="$2.$i"
        ((i += 1))
    done
    run mv "$path" "$dest"
}

legacy_unsynced_count() {
    python3 "$ROOT/tools/check-legacy-sync.py"
}

# The native store pulls from the sync service and does not read the Python
# database. Refuse before touching the install when a local note is newer than
# its last synced version, or has no sync watermark at all.
check_unsynced() {
    local count
    if ! count="$(legacy_unsynced_count)"; then
        if ((ALLOW_UNSYNCED)); then
            echo "install-native: warning: cannot inspect Python-era sync watermarks; continuing" >&2
            return 0
        fi
        echo "install-native: cannot inspect Python-era sync watermarks" >&2
        echo "install-native: fix the database or rerun with --allow-unsynced" >&2
        return 1
    fi
    if ((count == 0)); then
        return 0
    fi
    if ((ALLOW_UNSYNCED)); then
        if ((WARNED_UNSYNCED_COUNT != count)); then
            if ((count == 1)); then
                echo "install-native: warning: 1 local note has not reached sync; continuing" >&2
            else
                echo "install-native: warning: $count local notes have not reached sync; continuing" >&2
            fi
            WARNED_UNSYNCED_COUNT=count
        fi
        return 0
    fi
    if ((count == 1)); then
        echo "install-native: 1 local note has not reached sync" >&2
    else
        echo "install-native: $count local notes have not reached sync" >&2
    fi
    echo "install-native: the native store pulls from sync and does not read the Python database" >&2
    echo "install-native: run the Python app until sync is clean, or rerun with --allow-unsynced" >&2
    return 1
}

if ((BUILD)); then
    run cargo build --release --locked --manifest-path "$ROOT/native/Cargo.toml"
fi

for name in omacatch omacatch-app; do
    if [[ ! -x "$SOURCE_DIR/$name" ]]; then
        echo "install-native: missing executable: $SOURCE_DIR/$name" >&2
        echo "install-native: run cargo build --release --locked in $ROOT/native first" >&2
        exit 1
    fi
done

# First refuse without changing anything, then stop the Python service and
# check once more so a write committed between the two checks cannot slip by.
if ! check_unsynced; then
    exit 1
fi
PYTHON_WAS_ACTIVE=0
if command -v systemctl >/dev/null 2>&1 && systemctl --user is-active --quiet omacatch.service; then
    PYTHON_WAS_ACTIVE=1
    run systemctl --user stop omacatch.service || true
fi
if ! check_unsynced; then
    if ((PYTHON_WAS_ACTIVE)); then
        run systemctl --user start omacatch.service || true
    fi
    exit 1
fi

# Keep the Python-era launcher, if present, under a rollback name. A symlink is
# already a launcher indirection and can be replaced without preserving a copy.
if [[ -e "$BIN_DIR/omacatch" && ! -L "$BIN_DIR/omacatch" ]]; then
    if head -n 1 "$BIN_DIR/omacatch" 2>/dev/null | grep -q python; then
        backup_file "$BIN_DIR/omacatch" "$BIN_DIR/omacatch-python"
    else
        backup_file "$BIN_DIR/omacatch" "$BIN_DIR/omacatch.pre-native"
    fi
fi

run install -Dm755 "$SOURCE_DIR/omacatch" "$LIBEXEC_DIR/omacatch"
run install -Dm755 "$SOURCE_DIR/omacatch-app" "$LIBEXEC_DIR/omacatch-app"
run install -dm755 "$BIN_DIR"
run ln -sfn "$LIBEXEC_DIR/omacatch" "$BIN_DIR/omacatch"

# Replace the user-visible launch surface. The native app speaks the launcher
# socket protocol, not D-Bus activation, so Python activation files must not
# remain active after the cutover.
sed "s|Exec=omacatch$|Exec=$BIN_DIR/omacatch|" "$ROOT/data/com.omarchy.Omacatch.native.desktop" | write_file "$APP_DIR/com.omarchy.Omacatch.desktop"
run install -Dm644 "$ROOT/assets/omacatch.svg" "$ICON_DIR/com.omarchy.Omacatch.svg"
backup_file "$DBUS_DIR/com.omarchy.Omacatch.service" "$DBUS_DIR/com.omarchy.Omacatch.service.python-bak"
backup_file "$APP_DIR/com.omarchy.Omacatch.Capture.desktop" "$APP_DIR/com.omarchy.Omacatch.Capture.desktop.python-bak"

sed "s|@OMACATCH@|$BIN_DIR/omacatch|g" "$ROOT/packaging/hypr/omacatch-native.conf" | write_file "$HYPR_DIR/omacatch-native.conf"

# Existing installs already source these two generated snippets. Point both at
# the native snippet so no stale gapplication commands survive the cutover.
for legacy in omacatch-bind.conf omacatch-float.conf; do
    if [[ -e "$HYPR_DIR/$legacy" ]]; then
        backup_file "$HYPR_DIR/$legacy" "$HYPR_DIR/$legacy.python-bak"
        printf 'source = %s\n' "$HYPR_DIR/omacatch-native.conf" | write_file "$HYPR_DIR/$legacy"
    fi
done

# Stop and retire the Python resident unit before enabling the native one.
if command -v systemctl >/dev/null 2>&1; then
    run systemctl --user disable --now omacatch.service || true
fi
backup_file "$SYSTEMD_DIR/omacatch.service" "$SYSTEMD_DIR/omacatch.service.python-bak"
sed "s|ExecStart=/usr/lib/omacatch/omacatch-app|ExecStart=$LIBEXEC_DIR/omacatch-app|" \
    "$ROOT/packaging/systemd/omacatch-native.service" | write_file "$SYSTEMD_DIR/omacatch-native.service"
if command -v systemctl >/dev/null 2>&1; then
    run systemctl --user daemon-reload || true
    if ((START)); then
        run systemctl --user enable --now omacatch-native.service
    fi
else
    echo "install-native: systemctl not found; service file installed but not enabled" >&2
fi

if command -v hyprctl >/dev/null 2>&1 && [[ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" ]]; then
    run hyprctl reload >/dev/null || true
fi

cat <<EOF
Installed the native Omacatch binaries.

Launcher:  $BIN_DIR/omacatch
Resident:  $LIBEXEC_DIR/omacatch-app
Service:   $SYSTEMD_DIR/omacatch-native.service
Hyprland:  source = $HYPR_DIR/omacatch-native.conf

The Python resident service was disabled and its user-owned activation files
were moved to *.python-bak. Existing omacatch-bind.conf / omacatch-float.conf
sources now point at the native snippet.
EOF
