"""Frigate -> observations and coverage. Author: Claude (Claude Code on AI2).

Polls the events API (replayable and restart-safe; no broker subscription needed). Only allow-listed cameras are asked for, and only
id, camera, label and times are kept: sub labels (identities), boxes, zones, thumbnails and anything else in the record are never stored.
"""
import math
import re

import frigate_vision as fv
import household

SOURCE = "frigate"
LABELS = frozenset({"person", "dog", "cat", "car", "truck", "motorcycle", "bicycle", "package"})
EVENT_ID = re.compile(r"[A-Za-z0-9._-]{1,80}")
LOOKBACK_S = 86400          # first run: how far back to read
OVERLAP_S = 600             # every poll re-reads this much; duplicates are ignored
RETENTION_S = 30 * 86400
SKEW_S = 60                 # how far in the future a source timestamp may be
PAGE = 100


class SourceUnavailable(Exception):
    """The camera system did not give a usable answer."""


def allowed_cameras():
    """{camera id: place name}: the private allow-list, minus anything the household marked hidden. Empty = the world model is off."""
    hidden = {str(c).lower() for c in household.get("frigate_hidden")}
    return {cam: str(place) for cam, place in household.get("world_cameras").items() if cam.lower() not in hidden}


class FrigateSource:
    def __init__(self, get=None, page=PAGE):
        self.get, self.page = get or fv._get, page

    def _json(self, path, **params):
        try:
            return self.get(path, **params).json()
        except (fv.VisionUnavailable, ValueError) as e:
            raise SourceUnavailable(type(e).__name__) from None

    def health(self):
        """{camera: delivering frames with detection on}."""
        try:
            cameras = self._json("/api/stats")["cameras"]
            return {name: (c.get("camera_fps") or 0) > 0 and c.get("detection_enabled", True) is not False for name, c in cameras.items()}
        except (fv.HTTPStatusError, KeyError, TypeError, AttributeError):
            raise SourceUnavailable("bad stats") from None

    def events(self, camera, after, before):
        """Every event that started in (after, before), reading pages from newest to oldest."""
        found = []
        while True:
            try:
                page = self._json("/api/events", cameras=camera, after=after, before=before, limit=self.page)
                if not isinstance(page, list):
                    raise SourceUnavailable("bad events")
                found += page
                if len(page) < self.page:
                    return found
                oldest = min(e["start_time"] for e in page)
            except (fv.HTTPStatusError, KeyError, TypeError):
                raise SourceUnavailable("bad events") from None
            oldest += 1e-6                      # `before` is exclusive: keep events sharing the page's oldest time (duplicates are ignored)
            if oldest >= before:                # a full page sharing one timestamp: cannot page further, so do not claim completeness
                raise SourceUnavailable("too many events to page")
            before = oldest

    def event(self, event_id):
        """One event, or None when the camera system no longer has it."""
        try:
            return self._json(f"/api/events/{event_id}")
        except fv.HTTPStatusError as e:
            if e.status == 404:
                return None
            raise SourceUnavailable(f"HTTP {e.status}") from None


def _time(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0 else None


def normalize(record, camera, now):
    """The few fields we keep from one event record, or None if it is not usable."""
    if not isinstance(record, dict) or record.get("camera") != camera or record.get("false_positive"):
        return None
    event_id, label, start = record.get("id"), record.get("label"), _time(record.get("start_time"))
    if not (isinstance(event_id, str) and EVENT_ID.fullmatch(event_id) and isinstance(label, str) and label in LABELS and start):
        return None
    end = None
    if record.get("end_time") is not None:
        end = _time(record["end_time"])
        if end is None or end < start or end > now + SKEW_S:
            return None
    if start > now + SKEW_S or (end is not None and end < now - RETENTION_S):
        return None
    return {"event_id": event_id, "camera": camera, "label": label, "start": start, "end": end}


def apply(store, event, now, watching=True):
    """Record one normalized event. Returns how many observations were new. `watching` is False when the camera is not delivering:
    an event the camera system still lists as open is then not confirmation that anything is still in view."""
    new = store.add(SOURCE, event["event_id"], "start", event["camera"], event["label"], event["start"], now)
    if event["end"] is None:
        if watching:
            store.confirm_open(SOURCE, event["event_id"], now)
    else:
        new += store.add(SOURCE, event["event_id"], "end", event["camera"], event["label"], event["end"], now)
    return int(new)


def _poll_camera(store, source, camera, now, watching):
    cursor = store.cursor(camera)
    after = now - LOOKBACK_S if cursor is None else max(cursor - OVERLAP_S, now - RETENTION_S)
    stats = {"new": 0, "rejected": 0}
    seen = set()
    for record in source.events(camera, after, now + SKEW_S):
        event = normalize(record, camera, now)
        if event is None:
            stats["rejected"] += 1
            continue
        seen.add(event["event_id"])
        stats["new"] += apply(store, event, now, watching)
    for event_id in store.open_events(camera):          # long-running events started before the window: ask for each by id
        if event_id in seen:
            continue
        record = source.event(event_id)
        if record is None:
            row = store.db.execute("SELECT label FROM observation WHERE source=? AND event_id=? AND kind='start'", (SOURCE, event_id)).fetchone()
            stats["new"] += store.add(SOURCE, event_id, "lost", camera, row[0], now, now)
        elif event := normalize(record, camera, now):
            stats["new"] += apply(store, event, now, watching)
    store.set_cursor(camera, now)
    return stats


def poll(store, source, cameras, now):
    """One intake pass over the allow-listed cameras. Never raises for a camera system that is down: that is recorded as lost coverage,
    and the cursor stays put so the next successful pass reads what was missed."""
    totals = {"new": 0, "rejected": 0, "failed": []}
    try:
        health = source.health()
    except SourceUnavailable:
        health = None
    for camera in cameras:
        ok = False
        if health is not None:
            try:
                watching = bool(health.get(camera))
                stats = _poll_camera(store, source, camera, now, watching)
                totals["new"] += stats["new"]
                totals["rejected"] += stats["rejected"]
                ok = watching
            except SourceUnavailable:
                totals["failed"].append(camera)
        else:
            totals["failed"].append(camera)
        store.record_health(camera, now, ok)
    store.purge(now - RETENTION_S)
    return totals
