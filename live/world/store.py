"""SQLite store for the world model. Author: Claude (Claude Code on AI2).

Observations are immutable and keyed by (source, event_id, kind), so replayed or reordered input cannot change what is already known.
Current state is not stored: query.py derives it, so there is no projection that can drift or need rebuilding.
"""
import os
import sqlite3

DEFAULT_DB = "~/.local/share/nina/world.sqlite3"

MIGRATIONS = [  # append only; PRAGMA user_version records how many have run
    """
    CREATE TABLE observation (
        source TEXT NOT NULL, event_id TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('start','end','lost')),
        camera TEXT NOT NULL, label TEXT NOT NULL, observed_at REAL NOT NULL, ingested_at REAL NOT NULL,
        PRIMARY KEY (source, event_id, kind));
    CREATE INDEX observation_camera_time ON observation (camera, observed_at);
    CREATE TABLE open_confirmation (source TEXT NOT NULL, event_id TEXT NOT NULL, confirmed_at REAL NOT NULL, PRIMARY KEY (source, event_id));
    CREATE TABLE coverage (id INTEGER PRIMARY KEY, camera TEXT NOT NULL, ok INTEGER NOT NULL, from_ts REAL NOT NULL, to_ts REAL NOT NULL);
    CREATE INDEX coverage_camera_time ON coverage (camera, to_ts);
    CREATE TABLE cursor (camera TEXT PRIMARY KEY, polled_to REAL NOT NULL);
    """,
    # 2: people and things, what was observed about them, what was claimed, and what is currently believed (world/records.py)
    """
    CREATE TABLE entity (id TEXT PRIMARY KEY, type TEXT NOT NULL, name TEXT NOT NULL, aliases TEXT NOT NULL DEFAULT '[]',
        details TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL, updated_at REAL NOT NULL);
    CREATE TABLE evidence (id INTEGER PRIMARY KEY, at REAL NOT NULL, expires_at REAL NOT NULL, interaction TEXT NOT NULL,
        screen TEXT NOT NULL, source TEXT NOT NULL, entity_id TEXT, name TEXT NOT NULL, strength REAL NOT NULL);
    CREATE INDEX evidence_interaction ON evidence (interaction, at);
    CREATE INDEX evidence_entity ON evidence (entity_id, at);
    CREATE TABLE belief (interaction TEXT PRIMARY KEY, screen TEXT NOT NULL, entity_id TEXT, name TEXT NOT NULL, level TEXT NOT NULL,
        score REAL NOT NULL, support TEXT NOT NULL, updated_at REAL NOT NULL, expires_at REAL NOT NULL);
    CREATE TABLE claim (id INTEGER PRIMARY KEY, at REAL NOT NULL, interaction TEXT NOT NULL, screen TEXT NOT NULL,
        statement TEXT NOT NULL, subject_id TEXT, statement_confidence REAL, details TEXT NOT NULL DEFAULT '{}');
    CREATE INDEX claim_interaction ON claim (interaction, at);
    CREATE INDEX claim_subject ON claim (subject_id, at);
    CREATE TABLE attribution (id INTEGER PRIMARY KEY, claim_id INTEGER NOT NULL REFERENCES claim (id), at REAL NOT NULL,
        speaker_id TEXT, name TEXT NOT NULL, confidence REAL NOT NULL, level TEXT NOT NULL, basis TEXT NOT NULL);
    CREATE INDEX attribution_claim ON attribution (claim_id, id);
    CREATE INDEX attribution_speaker ON attribution (speaker_id, at);
    CREATE TABLE relationship (id INTEGER PRIMARY KEY, from_id TEXT NOT NULL, kind TEXT NOT NULL, to_id TEXT NOT NULL,
        evidence TEXT NOT NULL DEFAULT '[]', created_at REAL NOT NULL, ended_at REAL);
    CREATE INDEX relationship_from ON relationship (from_id, kind);
    CREATE TABLE continuity (screen TEXT PRIMARY KEY, entity_id TEXT, name TEXT NOT NULL, seen_at REAL NOT NULL, misses INTEGER NOT NULL DEFAULT 0);
    """,
]

MAX_GAP_S = 60          # health samples further apart than this leave a hole in coverage


class Store:
    def __init__(self, path=None):
        path = os.path.expanduser(path or os.environ.get("NINA_WORLD_DB") or DEFAULT_DB)
        os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))     # private from the first byte; WAL files inherit this mode
        self.db = sqlite3.connect(path, timeout=20)
        self.db.execute("PRAGMA journal_mode=WAL")
        self._migrate()

    def _migrate(self):
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError(f"database is newer (version {version}) than this code")
        for n, sql in enumerate(MIGRATIONS[version:], version + 1):
            self.db.executescript(f"BEGIN;{sql}PRAGMA user_version={n};COMMIT;")

    def close(self):
        self.db.close()

    # ------------------------------------------------------------ writes
    def add(self, source, event_id, kind, camera, label, observed_at, ingested_at):
        """True if this observation is new."""
        with self.db:
            cur = self.db.execute("INSERT OR IGNORE INTO observation VALUES (?,?,?,?,?,?,?)",
                                  (source, event_id, kind, camera, label, observed_at, ingested_at))
        return bool(cur.rowcount)

    def confirm_open(self, source, event_id, at):
        with self.db:
            self.db.execute("INSERT INTO open_confirmation VALUES (?,?,?) ON CONFLICT(source, event_id) "
                            "DO UPDATE SET confirmed_at=max(confirmed_at, excluded.confirmed_at)", (source, event_id, at))

    def record_health(self, camera, at, ok):
        """Extend the camera's latest coverage interval, or start a new one. Samples older than what is recorded are ignored."""
        with self.db:
            last = self.db.execute("SELECT id, ok, to_ts FROM coverage WHERE camera=? ORDER BY to_ts DESC, id DESC LIMIT 1", (camera,)).fetchone()
            if last and at <= last[2]:
                return
            if last and bool(last[1]) == bool(ok) and at - last[2] <= MAX_GAP_S:
                self.db.execute("UPDATE coverage SET to_ts=? WHERE id=?", (at, last[0]))
            else:
                self.db.execute("INSERT INTO coverage(camera, ok, from_ts, to_ts) VALUES (?,?,?,?)", (camera, int(bool(ok)), at, at))

    def set_cursor(self, camera, polled_to):
        with self.db:
            self.db.execute("INSERT INTO cursor VALUES (?,?) ON CONFLICT(camera) DO UPDATE SET polled_to=max(polled_to, excluded.polled_to)",
                            (camera, polled_to))

    def purge(self, before):
        """Retention: drop whole events last seen before `before` (never half an event, which would look still open), and old coverage."""
        with self.db:
            old = self.db.execute("""
                SELECT o.source, o.event_id FROM observation o LEFT JOIN open_confirmation c USING (source, event_id)
                GROUP BY o.source, o.event_id HAVING max(max(o.observed_at), coalesce(max(c.confirmed_at), 0)) < ?""", (before,)).fetchall()
            for table in ("observation", "open_confirmation"):
                self.db.executemany(f"DELETE FROM {table} WHERE source=? AND event_id=?", old)
            self.db.execute("DELETE FROM coverage WHERE to_ts < ?", (before,))
        return len(old)

    # ------------------------------------------------------------ reads used by intake
    def cursor(self, camera):
        row = self.db.execute("SELECT polled_to FROM cursor WHERE camera=?", (camera,)).fetchone()
        return row[0] if row else None

    def open_events(self, camera):
        """Events seen starting whose end we have not seen."""
        return [r[0] for r in self.db.execute("""
            SELECT s.event_id FROM observation s WHERE s.camera=? AND s.kind='start' AND NOT EXISTS
              (SELECT 1 FROM observation e WHERE e.source=s.source AND e.event_id=s.event_id AND e.kind IN ('end','lost'))
            ORDER BY s.observed_at""", (camera,))]
