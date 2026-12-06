"""Lightweight visual event journal for Nina. Author: Claude (Claude Code on AI1).

NOT continuous video processing. Only events that Frigate already detected (and only on the cameras listed in household `frigate_journal_cameras`)
are described, one short sentence each from a few frames, rate-limited, only when the model has an idle slot. Each entry keeps a timestamp, the camera,
the object label, the sentence, and links to Frigate's own clip and thumbnail (the original footage stays in Frigate and expires with its retention).
Searchable with SQLite FTS5. Everything is local; the database is mode 0600 under ~/.local/share/nina.

    python visual_journal.py run            # the service loop (nina-journal.service)
    python visual_journal.py poll           # one pass
    python visual_journal.py backfill 24    # one-time: describe the last 24 hours of detected events
    python visual_journal.py search "dog backyard" [--hours 24]
"""
import datetime as dt
import os
import re
import sqlite3
import sys
import time

import frigate_vision as fv
import household

DB = os.path.expanduser(os.environ.get("NINA_JOURNAL_DB", "~/.local/share/nina/visual_journal.sqlite3"))
POLL_S, PER_CYCLE, PER_HOUR, SETTLE_S, MAX_AGE_S, MERGE_S = 60, 3, 60, 20, 6 * 3600, 90
SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
  id INTEGER PRIMARY KEY, frigate_id TEXT UNIQUE, camera TEXT NOT NULL, label TEXT NOT NULL, start_ts REAL NOT NULL, end_ts REAL,
  description TEXT NOT NULL, clip_url TEXT, thumb_url TEXT, described_at REAL, model TEXT);
CREATE INDEX IF NOT EXISTS entries_time ON entries (start_ts);
CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(description, camera, label, content='entries', content_rowid='id');
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""
PROMPT = ("Describe in ONE short factual sentence what is visible in these frames from one {label} detection on the {cam} camera: what kind of thing it is, "
          "what it is doing, and roughly where in the frame. Do not identify anyone by face or name. If nothing clear is visible, say 'nothing clear'.")


def connect():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    fresh = not os.path.exists(DB)
    db = sqlite3.connect(DB, timeout=20)
    if fresh:
        os.chmod(DB, 0o600)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    return db


def _meta(db, k, default=None):
    r = db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r[0] if r else default


def _set_meta(db, k, v):
    with db:
        db.execute("INSERT INTO meta VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))


def add_entry(db, e, description, model="local"):
    base = fv.frigate_url()
    with db:
        cur = db.execute("INSERT OR IGNORE INTO entries(frigate_id,camera,label,start_ts,end_ts,description,clip_url,thumb_url,described_at,model) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (e["id"], e["camera"], e["label"], e["start_time"], e.get("end_time"), description,
                          f"{base}/api/events/{e['id']}/clip.mp4", f"{base}/api/events/{e['id']}/thumbnail.jpg", time.time(), model))
        if cur.rowcount:
            db.execute("INSERT INTO entries_fts(rowid,description,camera,label) VALUES (?,?,?,?)", (cur.lastrowid, description, e["camera"], e["label"]))
    return bool(cur.rowcount)


def search(db, query="", since=None, camera=None, label=None, limit=5):
    where, args = [], []
    if since: where.append("e.start_ts >= ?"); args.append(since)
    if camera: where.append("e.camera = ?"); args.append(camera)
    if label: where.append("e.label = ?"); args.append(label)
    words = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 2]
    if words:
        match = " OR ".join(f'"{w}"*' for w in words)
        sql = ("SELECT e.* FROM entries_fts f JOIN entries e ON e.id=f.rowid WHERE entries_fts MATCH ? " + "".join(f" AND {w}" for w in where) + " ORDER BY e.start_ts DESC LIMIT ?")
        rows = db.execute(sql, [match, *args, limit]).fetchall()
    else:
        rows = db.execute("SELECT e.* FROM entries e" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY e.start_ts DESC LIMIT ?", [*args, limit]).fetchall()
    cols = [c[0] for c in db.execute("SELECT * FROM entries LIMIT 0").description]
    return [dict(zip(cols, r)) for r in rows]


def count(db, since, camera=None, label=None):
    q, a = "SELECT COUNT(*) FROM entries WHERE start_ts >= ?", [since]
    if camera: q += " AND camera=?"; a.append(camera)
    if label: q += " AND label=?"; a.append(label)
    return db.execute(q, a).fetchone()[0]


# ------------------------------------------------------------------ writing the journal
def model_has_idle_slot():
    try:
        slots = fv._http("GET", fv.endpoint() + "/slots", timeout=5).json()
        return any(not s.get("is_processing") for s in slots)
    except (ConnectionError, ValueError):
        return False


def describe(e):
    """One sentence from three frames of the event's recording, requested on slot 0 (Hermes' slot) so Nina's voice slot is never queued behind it."""
    end = min(e["end_time"] or e["start_time"] + 10, e["start_time"] + 30)
    shots = fv.sample_frames(fv.get_recording(e["camera"], e["start_time"], end), 3)
    content = [fv.image_part(j) for _, j in shots] + [{"type": "text", "text": PROMPT.format(label=e["label"], cam=fv._spoken(e["camera"]))}]
    text, _ = fv.ask_model(content, max_tokens=80, system="You write short factual notes for a home camera journal.", id_slot=0)
    return re.sub(r"\s+", " ", text).strip()[:300]


def poll(db, since=None):
    cams = [c for c in household.get("frigate_journal_cameras")]
    if not cams or not fv.enabled():
        return 0
    labels = set(household.get("frigate_journal_labels"))
    cursor = since if since is not None else float(_meta(db, "cursor", time.time() - 3600))
    done_hour = db.execute("SELECT COUNT(*) FROM entries WHERE described_at >= ?", (time.time() - 3600,)).fetchone()[0]
    added = 0
    try:
        for cam in cams:
            evs = [e for e in fv.find_camera_events(cam, cursor - 5, time.time()) if e["label"] in labels and e.get("end_time") and e["has_clip"]]
            for e in evs:
                if added >= PER_CYCLE or done_hour + added >= PER_HOUR:
                    return added
                if time.time() - e["end_time"] < SETTLE_S:        # recording segments are still being written
                    continue
                if time.time() - e["end_time"] > MAX_AGE_S:
                    _set_meta(db, "cursor", max(cursor, e["start_time"])); continue
                if db.execute("SELECT 1 FROM entries WHERE frigate_id=?", (e["id"],)).fetchone():
                    continue
                prev = db.execute("SELECT id, end_ts FROM entries WHERE camera=? AND label=? AND start_ts>=? ORDER BY start_ts DESC LIMIT 1", (e["camera"], e["label"], e["start_time"] - MERGE_S - 600)).fetchone()
                if prev and prev[1] and e["start_time"] - prev[1] < MERGE_S:       # the same visit continuing: extend instead of describing again
                    with db: db.execute("UPDATE entries SET end_ts=? WHERE id=?", (e["end_time"], prev[0]))
                    continue
                if not model_has_idle_slot():
                    return added
                try:
                    desc = describe(e)
                except (fv.VisionUnavailable, fv.HTTPStatusError, ConnectionError, OSError, ValueError):
                    return added                                    # camera system or model is down: try again next cycle
                if desc and "nothing clear" not in desc.lower():
                    added += add_entry(db, e, desc)
                else:
                    add_entry(db, e, f"{e['label']} detected; nothing clear in the frames")
                _set_meta(db, "cursor", max(float(_meta(db, "cursor", 0)), e["start_time"]))
    except fv.VisionUnavailable:
        pass
    return added


# ------------------------------------------------------------------ answering from the journal
def _when(ts):
    d = dt.datetime.fromtimestamp(ts); today = dt.date.today()
    day = "today" if d.date() == today else "yesterday" if d.date() == today - dt.timedelta(days=1) else d.strftime("on %A")
    return f"{day} at {d.strftime('%-I:%M %p')}"


def answer(question, camera=None, label=None, since=None):
    """Speakable answer from the journal; '' when the journal has nothing relevant (the caller can then look at the recordings)."""
    db = connect()
    q = question.lower()
    rows = search(db, "" if (camera or label) else question, since=since, camera=camera, label=label, limit=4)
    if not rows:
        return ""
    if re.search(r"\b(how many|how often|count)\b", q):
        n = count(db, since or time.time() - 86400, camera, label)
        return f"My journal has {n} matching detection{'s' if n != 1 else ''} in that time. It only includes events the cameras detected."
    lines = [f"{_when(r['start_ts'])} on the {fv._spoken(r['camera'])} camera: {r['description'].rstrip('.').lower()}" for r in rows[:3]]
    lead = "The most recent in my journal was " if re.search(r"\blast time\b|\bwhen\b", q) else "My journal shows "
    return lead + "; before that, ".join(lines) + ". That is from my event journal, so it only covers things the cameras detected, and the descriptions can be wrong."


def main(argv):
    cmd = argv[0] if argv else "search"
    db = connect()
    if cmd == "run":
        while True:
            try:
                n = poll(db)
                if n: print(f"journal: +{n}", flush=True)
            except Exception as e:                                  # noqa: BLE001 - the loop must survive anything
                print("journal: pass failed:", type(e).__name__, str(e)[:100], flush=True)
            time.sleep(POLL_S)
    if cmd == "poll":
        print("added", poll(db)); return 0
    if cmd == "backfill":                                          # one-time: describe the detected events of the last N hours (default 24), same rate limits
        hrs, total = int(argv[1]) if len(argv) > 1 else 24, 0
        for _ in range(200):
            n = poll(db, since=time.time() - hrs * 3600); total += n
            if not n: break
            time.sleep(2)
        print("backfilled", total); return 0
    if cmd == "search":
        hrs = int(argv[argv.index("--hours") + 1]) if "--hours" in argv else 24 * 30
        q = " ".join(a for a in argv[1:] if not a.startswith("--") and not a.isdigit())
        for r in search(db, q, since=time.time() - hrs * 3600, limit=10):
            print(dt.datetime.fromtimestamp(r["start_ts"]).strftime("%m-%d %H:%M"), r["camera"], r["label"], "|", r["description"], "|", r["clip_url"])
        return 0
    raise SystemExit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]) or 0)
