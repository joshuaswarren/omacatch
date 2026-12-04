"""Native Rust cutover assets and installer behavior.

The installer test runs in a synthetic HOME/XDG tree with a fake systemctl, so it
proves the file layout and service transitions without touching this host.
"""

import os
import sqlite3
import stat
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tools" / "install-native.sh"


def write_executable(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def test_native_packaging_assets_are_pure_rust_and_systemd_user_scoped():
    pkgbuild = (REPO / "packaging" / "PKGBUILD.native").read_text()
    assert "pkgname=omacatch-native" in pkgbuild
    assert "cargo build --release --locked" in pkgbuild
    assert "install -Dm755 native/target/release/omacatch" in pkgbuild
    assert "install -Dm755 native/target/release/omacatch-app" in pkgbuild
    assert "packaging/systemd/omacatch-native.service" in pkgbuild
    assert "packaging/hypr/omacatch-native.conf" in pkgbuild

    unit = (REPO / "packaging" / "systemd" / "omacatch-native.service").read_text()
    assert "Type=simple" in unit
    assert "BusName" not in unit
    assert "ExecStart=/usr/lib/omacatch/omacatch-app" in unit
    assert "WantedBy=graphical-session.target" in unit
    assert "XDG_RUNTIME_DIR=%t" in unit
    assert "WAYLAND_DISPLAY=wayland-1" in unit

    hypr = (REPO / "packaging" / "hypr" / "omacatch-native.conf").read_text()
    assert "special:omacatch" in hypr
    assert "@OMACATCH@" in hypr

    desktop = (REPO / "data" / "com.omarchy.Omacatch.native.desktop").read_text()
    assert "Exec=omacatch" in desktop
    assert "DBusActivatable=true" not in desktop


def test_install_native_script_parses():
    result = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_install_native_cutover_sandbox(tmp_path):
    built = tmp_path / "built"
    prefix = tmp_path / "prefix"
    home = tmp_path / "home"
    config = tmp_path / "config"
    data = tmp_path / "data"
    fakebin = tmp_path / "fakebin"
    log = tmp_path / "systemctl.log"

    write_executable(built / "omacatch", "#!/bin/sh\nexit 0\n")
    write_executable(built / "omacatch-app", "#!/bin/sh\nexit 0\n")
    write_executable(fakebin / "systemctl", "#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$SYSTEMCTL_LOG\"\n")

    # Simulate the Python-era launcher, user unit, D-Bus activation file, and
    # Hypr snippet that the cutover must replace rather than leave active.
    old_bin = prefix / "bin" / "omacatch"
    write_executable(old_bin, "#!/usr/bin/env python3\nraise SystemExit(0)\n")
    old_unit = config / "systemd" / "user" / "omacatch.service"
    old_unit.parent.mkdir(parents=True, exist_ok=True)
    old_unit.write_text("[Service]\nExecStart=/usr/bin/omacatch --gapplication-service\n")
    old_dbus = data / "dbus-1" / "services" / "com.omarchy.Omacatch.service"
    old_dbus.parent.mkdir(parents=True, exist_ok=True)
    old_dbus.write_text("[D-BUS Service]\nExec=omacatch --gapplication-service\n")
    old_bind = config / "hypr" / "omacatch-bind.conf"
    old_bind.parent.mkdir(parents=True, exist_ok=True)
    old_bind.write_text("bind = SUPER CTRL, P, exec, gapplication launch com.omarchy.Omacatch\n")

    env = os.environ.copy()
    env.update(
        {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(config),
            "XDG_DATA_HOME": str(data),
            "SYSTEMCTL_LOG": str(log),
            "PATH": f"{fakebin}:{os.environ['PATH']}",
        }
    )
    result = subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "--skip-build",
            "--from",
            str(built),
            "--prefix",
            str(prefix),
            "--no-start",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr + result.stdout

    launcher = prefix / "bin" / "omacatch"
    assert launcher.is_symlink()
    assert launcher.resolve() == (prefix / "lib" / "omacatch" / "omacatch").resolve()
    assert os.access(prefix / "lib" / "omacatch" / "omacatch-app", os.X_OK)
    assert (prefix / "bin" / "omacatch-python").exists(), "the Python shim is kept for rollback"

    unit = (config / "systemd" / "user" / "omacatch-native.service").read_text()
    assert f"ExecStart={prefix}/lib/omacatch/omacatch-app" in unit
    assert "WantedBy=graphical-session.target" in unit
    assert not old_unit.exists(), "the Python resident unit is removed"
    assert (config / "systemd" / "user" / "omacatch.service.python-bak").exists()

    hypr = (config / "hypr" / "omacatch-native.conf").read_text()
    assert "special:omacatch" in hypr
    assert f"exec, {prefix}/bin/omacatch" in hypr
    assert "gapplication" not in hypr
    assert old_bind.read_text() == f"source = {config}/hypr/omacatch-native.conf\n"

    desktop = (data / "applications" / "com.omarchy.Omacatch.desktop").read_text()
    assert f"Exec={prefix}/bin/omacatch" in desktop
    assert "DBusActivatable=true" not in desktop
    assert not old_dbus.exists(), "the Python D-Bus activation file is removed"
    assert (data / "dbus-1" / "services" / "com.omarchy.Omacatch.service.python-bak").exists()

    calls = log.read_text().splitlines()
    assert "--user disable --now omacatch.service" in calls
    assert "--user daemon-reload" in calls
    assert all("enable --now omacatch-native.service" not in c for c in calls)

    # Re-running is idempotent and does not overwrite the rollback shim.
    old = (prefix / "bin" / "omacatch-python").read_bytes()
    result = subprocess.run(
        ["bash", str(SCRIPT), "--skip-build", "--from", str(built), "--prefix", str(prefix), "--no-start"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert (prefix / "bin" / "omacatch-python").read_bytes() == old


def test_install_native_refuses_unsynced_legacy_notes(tmp_path):
    built = tmp_path / "built"
    prefix = tmp_path / "prefix"
    home = tmp_path / "home"
    config = tmp_path / "config"
    data = tmp_path / "data"
    state = tmp_path / "state"
    fakebin = tmp_path / "fakebin"
    log = tmp_path / "systemctl.log"

    write_executable(built / "omacatch", "#!/bin/sh\nexit 0\n")
    write_executable(built / "omacatch-app", "#!/bin/sh\nexit 0\n")
    write_executable(fakebin / "systemctl", "#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$SYSTEMCTL_LOG\"\n")
    old_bin = write_executable(prefix / "bin" / "omacatch", "#!/usr/bin/env python3\nraise SystemExit(0)\n")

    db = state / "omacatch.db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE notes (id TEXT PRIMARY KEY, content TEXT NOT NULL, modified REAL NOT NULL)")
    conn.execute("CREATE TABLE note_sync (id TEXT PRIMARY KEY, last_synced REAL NOT NULL)")
    conn.execute("INSERT INTO notes VALUES ('synced', 'already uploaded', 10.0)")
    conn.execute("INSERT INTO note_sync VALUES ('synced', 10.0)")
    conn.execute("INSERT INTO notes VALUES ('local-only', 'made while the service was unreachable', 20.0)")
    conn.commit()
    conn.close()
    before = db.read_bytes()

    env = os.environ.copy()
    env.update(
        {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(config),
            "XDG_DATA_HOME": str(data),
            "OMACATCH_STATE_DIR": str(state),
            "SYSTEMCTL_LOG": str(log),
            "PATH": f"{fakebin}:{os.environ['PATH']}",
        }
    )
    args = ["bash", str(SCRIPT), "--skip-build", "--from", str(built), "--prefix", str(prefix), "--no-start"]
    result = subprocess.run(args, env=env, capture_output=True, text=True)
    assert result.returncode != 0
    assert "1 local note has not reached sync" in result.stderr
    assert "--allow-unsynced" in result.stderr
    assert old_bin.exists() and not old_bin.is_symlink(), "refusal must leave the Python launcher in place"
    assert db.read_bytes() == before, "the preflight only reads the legacy database"

    allowed = subprocess.run([*args, "--allow-unsynced"], env=env, capture_output=True, text=True)
    assert allowed.returncode == 0, allowed.stderr + allowed.stdout
    assert "1 local note has not reached sync" in allowed.stderr
    assert (prefix / "bin" / "omacatch").is_symlink()
    assert db.read_bytes() == before


def test_install_native_requires_both_binaries(tmp_path):
    built = tmp_path / "built"
    write_executable(built / "omacatch", "#!/bin/sh\nexit 0\n")
    result = subprocess.run(
        ["bash", str(SCRIPT), "--skip-build", "--from", str(built), "--prefix", str(tmp_path / "prefix"), "--no-start"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "omacatch-app" in result.stderr
