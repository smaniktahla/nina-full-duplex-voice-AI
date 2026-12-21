"""People records in the world database: entities, identity evidence, claims with their attributions, current beliefs.

Three things are kept apart: what was observed (evidence), what someone said (claim, never rewritten) and what Nina currently
thinks (belief, and the attribution of a claim to a speaker, which is added to rather than changed). People have stable ids;
names are editable labels and old names stay as aliases. Evidence and beliefs are short-lived; claims last longer. Nothing here
grants permissions. No images, audio or embeddings. See docs/identity.md."""
import json
import time
import uuid

from .store import Store

import retention                                                # noqa: E402  (live/ is on the path; limits come from the "retention" setting)


class Records:
    def __init__(self, path=None):
        self.store = Store(path)
        self.db = self.store.db
        self.purged_at = 0.0
        self.db.execute("PRAGMA busy_timeout=500")          # a locked database must not stall a voice turn

    def close(self):
        self.store.close()

    # ------------------------------------------------------------ entities
    def _people(self):
        for eid, name, aliases, details in self.db.execute("SELECT id, name, aliases, details FROM entity WHERE type='person'"):
            yield eid, name, json.loads(aliases), json.loads(details)

    def seed(self, profiles):
        """One person per enrolled voice profile, found again by speaker_id even after either name changes."""
        now = time.time()
        with self.db:
            for p in profiles:
                sid, name = p.get("speaker_id"), p.get("display_name")
                if not sid or not name:
                    continue
                found = next((e for e in self._people() if e[3].get("speaker_id") == sid), None)
                if not found:
                    self.db.execute("INSERT INTO entity VALUES (?,?,?,?,?,?,?)", ("person:" + uuid.uuid4().hex, "person", name,
                                    "[]", json.dumps({"speaker_id": sid}), now, now))
                elif name.casefold() not in [n.casefold() for n in [found[1], *found[2]]]:
                    self.db.execute("UPDATE entity SET aliases=?, updated_at=? WHERE id=?", (json.dumps(found[2] + [name]), now, found[0]))

    def resolve(self, name):
        """(entity id, current name) for a name or alias, or None: unknown and ambiguous names stay unresolved."""
        want = (name or "").casefold()
        hits = [(e[0], e[1]) for e in self._people() if want in [n.casefold() for n in [e[1], *e[2]]]]
        return hits[0] if len(hits) == 1 else None

    def names(self):
        return [n for e in self._people() for n in [e[1], *e[2]]]

    def rename(self, entity_id, name):
        row = self.db.execute("SELECT name, aliases FROM entity WHERE id=?", (entity_id,)).fetchone()
        aliases = json.loads(row[1])
        with self.db:
            self.db.execute("UPDATE entity SET name=?, aliases=?, updated_at=? WHERE id=?",
                            (name, json.dumps(sorted({*aliases, row[0]})), time.time(), entity_id))

    # ------------------------------------------------------------ observations and beliefs
    def evidence(self, interaction, screen, source, entity_id, name, strength, ttl):
        now = time.time()
        self.purge_if_due(now)
        with self.db:
            return self.db.execute("INSERT INTO evidence(at, expires_at, interaction, screen, source, entity_id, name, strength) "
                                   "VALUES (?,?,?,?,?,?,?,?)", (now, now + ttl, interaction, screen, source, entity_id, name,
                                                                strength)).lastrowid

    def belief(self, interaction, screen, entity_id, name, level, score, ttl):
        now = time.time()
        support = [r[0] for r in self.db.execute("SELECT id FROM evidence WHERE interaction=? ORDER BY id DESC LIMIT 10", (interaction,))]
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO belief VALUES (?,?,?,?,?,?,?,?,?)",
                            (interaction, screen, entity_id, name, level, score, json.dumps(support), now, now + ttl))

    # ------------------------------------------------------------ presence continuity: who was last directly observed at a screen
    def continuity(self, screen):
        row = self.db.execute("SELECT c.entity_id, coalesce(e.name, c.name), c.seen_at, c.misses FROM continuity c "
                              "LEFT JOIN entity e ON e.id = c.entity_id WHERE c.screen=?", (screen,)).fetchone()
        return dict(zip(("entity_id", "name", "seen_at", "misses"), row)) if row else None

    def keep_continuity(self, screen, entity_id, name, seen_at, misses=0):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO continuity VALUES (?,?,?,?,?)", (screen, entity_id, name, seen_at, misses))

    def drop_continuity(self, screen):
        with self.db:
            self.db.execute("DELETE FROM continuity WHERE screen=?", (screen,))

    # ------------------------------------------------------------ claims
    def claim(self, interaction, screen, statement, subject_id=None, details=None):
        with self.db:
            return self.db.execute("INSERT INTO claim(at, interaction, screen, statement, subject_id, details) VALUES (?,?,?,?,?,?)",
                                   (time.time(), interaction, screen, statement, subject_id, json.dumps(details or {}))).lastrowid

    def attribute(self, claim_id, speaker_id, name, confidence, level, basis):
        with self.db:
            self.db.execute("INSERT INTO attribution(claim_id, at, speaker_id, name, confidence, level, basis) VALUES (?,?,?,?,?,?,?)",
                            (claim_id, time.time(), speaker_id, name, confidence, level, json.dumps(basis)))

    def claims(self, interaction=None, person=None, since=0.0, limit=50):
        """Claims with their latest attribution, newest first, narrowed by interaction, person (subject or speaker) and time."""
        rows = self.db.execute("""
            SELECT c.id, c.at, c.interaction, c.screen, c.statement, c.subject_id, c.details,
                   a.speaker_id, a.name, a.confidence, a.level
            FROM claim c LEFT JOIN attribution a ON a.id = (SELECT max(id) FROM attribution WHERE claim_id = c.id)
            WHERE (:interaction IS NULL OR c.interaction = :interaction) AND (:person IS NULL OR c.subject_id = :person OR a.speaker_id = :person) AND c.at >= :since
            ORDER BY c.at DESC, c.id DESC LIMIT :limit""", {"interaction": interaction, "person": person, "since": since, "limit": limit})
        keys = ("id", "at", "interaction", "screen", "statement", "subject_id", "details", "speaker_id", "name", "confidence", "level")
        return [dict(zip(keys, r), details=json.loads(r[6])) for r in rows]

    def set_subject(self, claim_id, entity_id):
        with self.db:
            self.db.execute("UPDATE claim SET subject_id=? WHERE id=? AND subject_id IS NULL", (entity_id, claim_id))

    def update_details(self, claim_id, **changes):
        row = self.db.execute("SELECT details FROM claim WHERE id=?", (claim_id,)).fetchone()
        with self.db:
            self.db.execute("UPDATE claim SET details=? WHERE id=?", (json.dumps(dict(json.loads(row[0]), **changes)), claim_id))

    def import_legacy(self, facts):
        """Facts saved before claims existed: brought in once, unowned and unused until assigned."""
        if self.db.execute("SELECT 1 FROM entity WHERE id='meta:legacy-imported'").fetchone():
            return 0
        for fact in facts:
            self.claim("legacy", "", fact[:300], details={"legacy": True, "promoted": False})
        now = time.time()
        with self.db:
            self.db.execute("INSERT INTO entity VALUES ('meta:legacy-imported','meta','legacy facts imported','[]','{}',?,?)", (now, now))
        return len(facts)

    def assign(self, claim_id, person_id):
        """The owner says whose a fact is; None means the household's."""
        row = self.db.execute("SELECT details FROM claim WHERE id=?", (claim_id,)).fetchone()
        if not row:
            return False
        details = dict(json.loads(row[0]), promoted=True, household=person_id is None)
        with self.db:
            self.db.execute("UPDATE claim SET subject_id=?, details=? WHERE id=?", (person_id, json.dumps(details), claim_id))
        return True

    def delete_claim(self, claim_id):
        with self.db:
            self.db.execute("DELETE FROM attribution WHERE claim_id=?", (claim_id,))
            self.db.execute("DELETE FROM claim WHERE id=?", (claim_id,))

    def forget(self, words):
        """The speaker asked for it to be forgotten: delete, don't just mark."""
        ids = [(r[0],) for r in self.db.execute("SELECT id FROM claim WHERE instr(lower(statement), lower(?))", (words,))]
        with self.db:
            self.db.executemany("DELETE FROM attribution WHERE claim_id=?", ids)
            self.db.executemany("DELETE FROM claim WHERE id=?", ids)
        return len(ids)

    def purge_if_due(self, now):
        if now - self.purged_at >= 3600:
            self.purge(now)

    def purge(self, now=None):
        now = now or time.time()
        self.purged_at = now
        limits = retention.config()
        keep, unconfirmed = limits["identity_s"], limits["claims_days"] * 86400
        with self.db:
            self.db.execute("DELETE FROM continuity WHERE seen_at < ?", (now - keep,))
            self.db.execute("DELETE FROM evidence WHERE at < ?", (now - keep,))
            self.db.execute("DELETE FROM belief WHERE updated_at < ?", (now - keep,))
            old = self.db.execute("""SELECT id FROM claim WHERE at < ? AND json_extract(details, '$.promoted') IS NOT 1
                AND json_extract(details, '$.legacy') IS NOT 1""", (now - unconfirmed,)).fetchall()
            self.db.executemany("DELETE FROM attribution WHERE claim_id=?", old)
            self.db.executemany("DELETE FROM claim WHERE id=?", old)
