#!/usr/bin/env python3
"""Wake latency as the compositor sees it: from the launcher's exec to Hyprland announcing the
omacatch window as the active window (`activewindowv2` on the event socket). The window keeps
its last frame while parked, so being active on screen is what the user waits for.

Usage: wake-compositor.py <release-dir> [runs]   (a resident omacatch-app must be running)
"""
import glob
import json
import os
import socket
import subprocess
import sys
import time

bin_dir = sys.argv[1]
runs = int(sys.argv[2]) if len(sys.argv) > 2 else 10
hypr = glob.glob(os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/run/user/1000"), "hypr", "*"))[0]


def request(cmd):
    s = socket.socket(socket.AF_UNIX)
    s.connect(os.path.join(hypr, ".socket.sock"))
    s.sendall(cmd.encode())
    out = b""
    while chunk := s.recv(65536):
        out += chunk
    return out.decode()


pid = int(subprocess.run(["pgrep", "-n", "omacatch-app"], capture_output=True, text=True).stdout)
addr = next(c["address"] for c in json.loads(request("j/clients")) if c["pid"] == pid)
want = "activewindowv2>>" + addr.removeprefix("0x")

samples = []
for _ in range(runs):
    subprocess.run([os.path.join(bin_dir, "omacatch"), "--hide"], check=True)
    time.sleep(0.4)
    events = socket.socket(socket.AF_UNIX)
    events.connect(os.path.join(hypr, ".socket2.sock"))
    events.settimeout(2)
    t = time.perf_counter()
    subprocess.Popen([os.path.join(bin_dir, "omacatch")])
    buf = b""
    while want.encode() not in buf:
        buf += events.recv(65536)
    samples.append((time.perf_counter() - t) * 1e3)
    events.close()
    time.sleep(0.3)
samples.sort()
print("wake_to_active_ms", " ".join(f"{s:.2f}" for s in samples))
print(f"wake_to_active_p50 {samples[len(samples) // 2]:.2f} ms, max {samples[-1]:.2f} ms")
