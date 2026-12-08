"""State, last seen and changes. Author: Claude (Claude Code on AI2).

A detection says something was seen. The lack of one says nothing: there is deliberately no "absent" state.

    observed_present  an event is still open and was confirmed just now
    last_observed     we are watching; it was seen before, not confirmed now
    unknown           we are watching and have no record of it
    stale             nothing has checked this camera recently
    unavailable       the camera or camera system is not delivering
"""
from world.store import MAX_GAP_S

FRESH_S = 60
STATES = ("observed_present", "last_observed", "unknown", "stale", "unavailable")
MAX_CHANGES = 200


class CameraNotCovered(Exception):
    """The camera is not on the allow-list; nothing about it is answered."""


def _require(cameras, camera):
    if camera not in cameras:
        raise CameraNotCovered(camera)


def _health(store, camera, now):
    row = store.db.execute("SELECT ok, to_ts FROM coverage WHERE camera=? ORDER BY to_ts DESC, id DESC LIMIT 1", (camera,)).fetchone()
    if row is None or now - row[1] > FRESH_S:
        return "stale", row[1] if row else None
    return ("ok" if row[0] else "unavailable"), row[1]


def _events(store, camera, label):
    """One row per event: (event_id, label, start, end, lost, confirmed_at)."""
    return store.db.execute("""
        SELECT o.event_id, o.label,
               min(CASE WHEN o.kind='start' THEN o.observed_at END), max(CASE WHEN o.kind='end' THEN o.observed_at END),
               max(o.kind='lost'), max(c.confirmed_at)
        FROM observation o LEFT JOIN open_confirmation c USING (source, event_id)
        WHERE o.camera=? AND (? IS NULL OR o.label=?) GROUP BY o.source, o.event_id""", (camera, label, label)).fetchall()


def last_seen(store, cameras, camera, label=None):
    """The most recent moment something was verifiably in view, or None. {at, label, event_id, ongoing_when_checked}."""
    _require(cameras, camera)
    best = None
    for event_id, seen_label, start, end, lost, confirmed in _events(store, camera, label):
        at = end if end is not None else max(start, confirmed or start)
        if best is None or at > best["at"]:
            best = {"at": at, "label": seen_label, "event_id": event_id, "ongoing_when_checked": end is None and not lost}
    return best


def state(store, cameras, camera, label, now):
    _require(cameras, camera)
    health, checked = _health(store, camera, now)
    seen = last_seen(store, cameras, camera, label)
    present = [e for e in _events(store, camera, label) if e[3] is None and not e[4] and e[5] is not None and now - e[5] <= FRESH_S]
    if health != "ok":
        value = health
    elif present:
        value = "observed_present"
    else:
        value = "last_observed" if seen else "unknown"
    return {"camera": camera, "place": cameras[camera], "label": label, "state": value, "as_of": now, "checked_at": checked, "last_seen": seen}


def gaps(store, camera, since, until):
    """Periods in [since, until] when we cannot say we were watching."""
    covered = store.db.execute("SELECT from_ts, to_ts FROM coverage WHERE camera=? AND ok=1 AND to_ts>=? AND from_ts<=? ORDER BY from_ts",
                               (camera, since, until)).fetchall()
    if not covered:
        return [(since, until)]
    out, edge = [], since
    for n, (start, end) in enumerate(covered):
        # Separate intervals always mean a real interruption; only the window's own edges get a sampling tolerance.
        if start > edge and (n > 0 or start - edge > MAX_GAP_S or _down_between(store, camera, edge, start)):
            out.append((edge, start))
        edge = max(edge, end)
    if until - edge > MAX_GAP_S or (until > edge and _down_between(store, camera, edge, until)):
        out.append((edge, until))
    return out


def _down_between(store, camera, since, until):
    return store.db.execute("SELECT 1 FROM coverage WHERE camera=? AND ok=0 AND to_ts>=? AND from_ts<=? LIMIT 1", (camera, since, until)).fetchone() is not None


def changes(store, cameras, camera, since, until, label=None, limit=MAX_CHANGES):
    """Detections that started or ended in the window, oldest first, with what we could not see. Keeps the newest `limit`."""
    _require(cameras, camera)
    names = {"start": "detection_started", "end": "detection_ended", "lost": "detection_lost"}
    rows = store.db.execute("""
        SELECT kind, label, observed_at, event_id FROM observation
        WHERE camera=? AND observed_at BETWEEN ? AND ? AND (? IS NULL OR label=?)
        ORDER BY observed_at DESC, event_id, kind LIMIT ?""", (camera, since, until, label, label, limit + 1)).fetchall()
    missing = gaps(store, camera, since, until)
    return {"camera": camera, "place": cameras[camera], "since": since, "until": until,
            "changes": [{"kind": names[k], "label": lbl, "at": at, "event_id": eid} for k, lbl, at, eid in reversed(rows[:limit])],
            "truncated": len(rows) > limit, "coverage_complete": not missing, "gaps": missing}
