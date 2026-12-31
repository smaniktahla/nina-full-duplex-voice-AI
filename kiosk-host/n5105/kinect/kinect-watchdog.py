#!/usr/bin/env python3
"""Kinect watchdog: recover the capture stream and the echo-cancel mic after a USB re-enumeration.

Checks every INTERVAL seconds:
  1. http://127.0.0.1:8768/snapshot.jpg must return 200 (503 = newest frame > 2 s old).
  2. PipeWire must expose the node nina_ec_source.
After FAILS consecutive failures it restarts the affected pieces, at most once per COOLDOWN seconds each.
"""
import subprocess, sys, time, urllib.request, urllib.error

INTERVAL, FAILS, COOLDOWN = 15, 3, 120
USER, UID = "salil", 1000
last = {"video": 0.0, "audio": 0.0}
bad = {"video": 0, "audio": 0}


def log(msg):
    print(msg, flush=True)


def video_ok():
    try:
        with urllib.request.urlopen("http://127.0.0.1:8768/snapshot.jpg", timeout=5) as r:
            return r.status == 200 and len(r.read()) > 1000
    except (urllib.error.URLError, OSError):
        return False


def user_cmd(*args):
    return subprocess.run(
        ["runuser", "-u", USER, "--", "env", f"XDG_RUNTIME_DIR=/run/user/{UID}", *args],
        capture_output=True, text=True, timeout=30)


def audio_ok():
    try:
        out = user_cmd("pw-cli", "ls", "Node").stdout
    except (subprocess.TimeoutExpired, OSError):
        return False
    return "nina_ec_source" in out


def systemctl(*args):
    subprocess.run(["systemctl", *args], timeout=60)


def recover(kind):
    now = time.monotonic()
    if now - last[kind] < COOLDOWN:
        return
    last[kind] = now
    if kind == "video":
        log("video stalled: restarting nina-kinect-capture")
        systemctl("restart", "nina-kinect-capture")
    else:
        log("nina_ec_source missing: restarting pipewire stack and nina-kinect-voice")
        user_cmd("systemctl", "--user", "restart", "pipewire", "pipewire-pulse", "wireplumber")
        time.sleep(5)
        systemctl("restart", "nina-kinect-voice")


while True:
    for kind, ok in (("video", video_ok), ("audio", audio_ok)):
        if ok():
            if bad[kind] >= FAILS:
                log(f"{kind} recovered")
            bad[kind] = 0
        else:
            bad[kind] += 1
            if bad[kind] >= FAILS:
                recover(kind)
    time.sleep(INTERVAL)
