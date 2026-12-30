"""One small health summary for the home dashboard, management by exception. Author: Claude (Claude Code on AI2).

Numbers and names only: no images, no transcripts. `ok` is true unless something that should be working is not; `problems` says
what, in plain words, so the dashboard can stay quiet until it is not ok."""
import time

WINDOW_S = 3600


class Disconnects:
    """Recent voice-client disconnects per endpoint, to show a flapping connection."""

    def __init__(self, clock=time.time):
        self.clock, self.events = clock, []

    def record(self, endpoint, lived_s):
        self.events = [e for e in self.events if e[0] > self.clock() - WINDOW_S] + [(self.clock(), endpoint, round(lived_s, 1))]

    def count(self, endpoint=None):
        cutoff = self.clock() - WINDOW_S
        return sum(1 for at, ep, _ in self.events if at > cutoff and (endpoint is None or ep == endpoint))


def build(expected, connected, cameras, model_ok, disconnects, last):
    """expected: endpoint names that should be connected; connected: names that are; cameras: {name: bool or None} for screens
    that have a camera; model_ok: bool or None; last: vision.LAST."""
    problems = []
    voice = {}
    for name in sorted(expected):
        up = name in connected
        voice[name] = {"connected": up, "disconnects_1h": disconnects.count(name)}
        if not up:
            problems.append("%s voice client is not connected" % name)
        elif voice[name]["disconnects_1h"] >= 5:
            problems.append("%s voice connection keeps dropping (%d in the last hour)" % (name, voice[name]["disconnects_1h"]))
    cams = {}
    for name, ok in sorted(cameras.items()):
        cams[name] = {"fresh_frame": ok, "capture_ms": (last.get(name) or {}).get("capture_ms")}
        if ok is False:
            problems.append("%s camera has no fresh frame" % name)
    if model_ok is False:
        problems.append("vision model is not answering")
    latest = last.get("model") or {}
    return {"ok": not problems, "problems": problems, "voice": voice, "cameras": cams,
            "vision_model": {"up": model_ok, "last_inference_ms": latest.get("inference_ms")}}
