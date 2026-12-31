"""Tentative identity: the reply model hears a name only as strongly as the evidence supports. All people here are synthetic."""
import asyncio
import os
import re
import sys
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
import face_identity
import identity
import presence
import vision
from world.records import Records

SERVER = open(os.path.join(os.path.dirname(__file__), "..", "live", "server.py")).read()


def env(screens="office", cameras='{"office": "http://127.0.0.1:1/s.jpg"}', host="user@service-host"):
    return patch.dict(os.environ, {"NINA_FACE_SCREENS": screens, "NINA_ENDPOINT_CAMERAS": cameras,
                                   "NINA_COMPREFACE_SSH": host, "NINA_CAMERA_SSH": "user@legacy-camera"})


def test_only_opted_in_screens_with_their_own_camera():
    with env():
        assert identity.enabled("office") and not identity.enabled("laptop")
    with env(screens="office laptop"):
        assert not identity.enabled("laptop")                            # listed but no camera of its own: no borrowing
    with env(host=""):
        assert not identity.enabled("office")
    with env(screens=""), patch.object(identity.household, "get", return_value=[]):
        assert not identity.enabled("office")


def test_look_reports_each_face_and_fails_quietly():
    subjects = [[{"subject": "alex", "similarity": 0.97}], [{"subject": "sam", "similarity": 0.60}]]

    async def run():
        with env(), patch.object(vision, "fresh_snapshot", AsyncMock(return_value=b"frame")), \
             patch.object(face_identity, "match_faces", AsyncMock(return_value=subjects)):
            assert await identity.look("office") == [("alex", "face"), None]
        with env(), patch.object(vision, "fresh_snapshot", AsyncMock(return_value=None)):
            assert await identity.look("office") is None
        with env(), patch.object(vision, "fresh_snapshot", AsyncMock(side_effect=OSError("down"))):
            assert await identity.look("office") is None

    asyncio.run(run())


def method_until(name, following):
    """server.py needs the whole voice stack to import, so run just this method from its source."""
    src = re.search(r"\n    (async def %s\(.*?)\n    %s\(" % (name, following), SERVER, re.S).group(1)
    scope = {"asyncio": asyncio, "identity": identity}
    exec("\n".join(line[4:] if line.startswith("    ") else line for line in src.splitlines()), scope)
    return scope[name]


class Session:
    spk_task = face_task = None
    t = 100_000

    def __init__(self):
        self.belief = presence.Belief(["Alex", "Sam"])

    def now(self):
        return self.t


def test_reply_waits_briefly_and_never_logs_names():
    ident = method_until("who_is_here", "def keep_released")
    logged = []
    ident.__globals__["log"] = lambda *a: logged.append(" ".join(map(str, a)))

    async def run():
        s = Session()
        assert await ident(s) == ""
        s.belief.observe("voice", "Alex", 100)

        async def slow_face():
            await asyncio.sleep(0.2)
            s.belief.observe("face", "Alex", 100)

        s.face_task = asyncio.ensure_future(slow_face())
        assert "probably Alex" in await ident(s, wait_s=0.01)            # not held up
        await s.face_task                                                # and not cancelled
        assert "speaking is Alex" in await ident(s)

    asyncio.run(run())
    assert logged and not any("Alex" in line for line in logged)


def test_duplicate_photos_of_one_person_do_not_beat_themselves():
    import face_identity
    face = [{"subject": "alex", "similarity": 0.87}, {"subject": "Alex", "similarity": 0.87}, {"subject": "sam", "similarity": 0.3}]
    assert face_identity.confirmed_candidate([face]) == "alex"
    face.append({"subject": "kim", "similarity": 0.82})
    assert face_identity.confirmed_candidate([face]) is None          # a different person that close still blocks


def belief():
    return presence.Belief(["Alex", "Sam"])


def level(b, t):
    a = b.assess(t)
    return a["name"], a["level"]


def test_signals_build_up_fade_and_end():
    b = belief()
    assert level(b, 0) == ("", "unknown") and b.note(0) == ""
    b.observe("face_weak", "alex", 0)
    assert level(b, 0) == ("Alex", "tentative") and "Do not use the name" in b.note(0)
    b.observe("voice", "Alex", 1)
    assert level(b, 1) == ("Alex", "likely")
    b.heard("my name is Alex", 2)
    assert level(b, 2) == ("Alex", "established") and "'Hi Alex'" in b.note(2)
    assert level(b, 3600) == ("", "unknown")
    for _ in range(20):
        b.observe("voice", "Alex", 4000)
    assert level(b, 4000) == ("Alex", "likely")                          # one kind of signal never establishes anyone


def test_conflicts_and_corrections_weaken():
    for first, second in ((("voice", "Alex"), ("face", "Sam")), (("face", "Sam"), ("voice", "Alex"))):
        b = belief()
        b.observe(*first, 0)
        b.observe(*second, 0)
        assert b.assess(0)["level"] == "conflict" and "Do not use either name" in b.note(0)
    b = belief()
    b.observe("face", "Alex", 0)
    b.heard("no, I'm Sam", 1)
    assert level(b, 1) == ("Sam", "likely")
    for denial in ("I'm not Alex", "that's not me"):
        b = belief()
        b.observe("face", "Alex", 0)
        b.heard(denial, 1)
        b.observe("face", "Alex", 2)                                     # the camera does not argue back
        assert level(b, 2) == ("", "unknown")


def test_introductions_and_asking():
    b = belief()
    for words in ("I'm tired", "my name is not important", "call me tomorrow"):
        b.heard(words, 0)
    assert level(b, 0) == ("", "unknown")
    b.observe("face", "Alex", 0)
    assert "Ask 'Are you Alex?' only if" in b.note(0)
    b.nina_said("Before I check: are you Alex?", 1)
    b.heard("yes", 5)
    assert level(b, 5) == ("Alex", "established")
    b = belief()
    b.observe("face", "Alex", 0)
    b.nina_said("Are you Alex?", 1)
    b.heard("no", 3)
    assert level(b, 3) == ("", "unknown")
    b.observe("voice", "Sam", 4)
    b.nina_said("Are you Sam?", 5)
    b.heard("what time is it", 6)
    assert "do not ask again" in b.note(6)
    b.heard("hello", 500)                                                # long silence: could be anyone now
    assert level(b, 500) == ("", "unknown")


def records(tmp_path):
    r = Records(str(tmp_path / "world.sqlite3"))
    r.seed([{"speaker_id": "a1", "display_name": "Alex"}, {"speaker_id": "s1", "display_name": "Sam"}])
    return r


def test_uncertain_memories_stay_with_the_interaction(tmp_path):
    r = records(tmp_path)
    assert presence.is_personal("The user rides a motorcycle") and presence.is_personal("Sam likes tea", ["Sam"])
    assert not presence.is_personal("The bins go out on Tuesday", ["Sam"])
    old = presence.Belief(records=r)
    assert presence.hold(old, "My favourite colour is green", 0) is None
    b = presence.Belief(records=r)
    b.screen = "office"
    b.observe("voice", "Alex", 0)
    assert presence.hold(b, "I own a motorcycle", 0) is None
    assert presence.release(b, 0) == []                                  # likely is not enough
    held = r.claims(b.interaction)[0]
    assert (held["level"], held["name"], held["screen"]) == ("likely", "Alex", "office")
    assert held["speaker_id"] == held["subject_id"] == r.resolve("alex")[0]
    b.observe("face", "Alex", 1)
    assert presence.release(b, 1) == ["I own a motorcycle (said by Alex)"]
    after = r.claims(b.interaction)[0]
    assert after["level"] == "established" and after["statement"] == "I own a motorcycle"
    assert r.db.execute("SELECT count(*) FROM attribution WHERE claim_id=?", (after["id"],)).fetchone()[0] == 2   # added, not rewritten
    assert presence.release(b, 1) == [] and r.claims(old.interaction)[0]["level"] == "unknown"
    assert presence.hold(b, "The bins go out on Tuesday", 1, household_fact=True) == "The bins go out on Tuesday"
    assert r.forget("motorcycle") == 1 and not r.claims(person=r.resolve("Alex")[0], limit=1)[0]["statement"].count("motorcycle")


def test_a_fact_held_twice_is_recorded_once(tmp_path):
    r = records(tmp_path)
    b = presence.Belief(records=r)
    b.observe("voice", "Alex", 0)
    assert presence.hold(b, "I like tea", 0) is None and presence.hold(b, "I like tea", 1) is None
    assert len(r.claims(b.interaction)) == 1
    b.observe("face", "Alex", 2)
    assert presence.release(b, 2) == ["I like tea (said by Alex)"]


def test_a_silent_tool_call_uses_up_the_request_and_the_hold_is_said_once():
    assert re.search(r'if tool and kind != "speech":\n\s+self\.user_buf = ""', SERVER)
    body = re.search(r"\n    (def say_held\(.*?)\n    def keep_released", SERVER, re.S).group(1)
    scope = {"asyncio": asyncio}
    exec("\n".join(line[4:] if line.startswith("    ") else line for line in body.splitlines()), scope)

    class S:
        gen, held_asked_at, t, said = 1, None, 100_000, 0

        def now(self):
            return self.t

        def speak(self, text, final=False):
            self.said += 1

        def set_state(self, state):
            pass

        def convo_add(self, *a):
            pass

        async def send(self, **m):
            pass

    async def run():
        s = S()
        for _ in range(7):
            scope["say_held"](s, "Alex", 1)
            s.t += 600
        assert s.said == 1
        s.t += 60_000
        scope["say_held"](s, "Alex", 1)
        assert s.said == 2
    asyncio.run(run())


def test_a_claim_heard_from_someone_else_is_not_moved(tmp_path):
    b = presence.Belief(records=records(tmp_path))
    b.observe("voice", "Sam", 0)
    presence.hold(b, "I am allergic to nuts", 0)
    b.heard("I'm Alex", 1)
    b.observe("face", "Alex", 2)
    assert presence.release(b, 2) == []


def test_stable_ids_survive_renames_and_unknown_people_stay_unresolved(tmp_path):
    r = records(tmp_path)
    alex = r.resolve("Alex")[0]
    r.rename(alex, "Alexandra")
    r.seed([{"speaker_id": "a1", "display_name": "Alex"}])
    assert r.resolve("alex") == r.resolve("Alexandra") == (alex, "Alexandra") and len(r.names()) == 3
    b = presence.Belief(records=r)
    b.observe("face", "alex", 0)
    b.heard("my name is Zed", 1)
    rows = r.db.execute("SELECT entity_id, name FROM evidence ORDER BY id").fetchall()
    assert rows == [(alex, "Alexandra"), (None, "Zed")] and r.resolve("Zed") is None
    assert r.db.execute("SELECT count(*) FROM belief").fetchone()[0] == 1
    r.purge(now=10**10)
    assert not r.db.execute("SELECT 1 FROM evidence UNION ALL SELECT 1 FROM belief").fetchone()
    assert r.resolve("Alex")


def test_a_broken_database_never_costs_a_turn(tmp_path):
    r = records(tmp_path)
    b = presence.Belief(["Alex"], r)
    r.close()
    b.observe("voice", "Alex", 0)
    assert "probably Alex" in b.note(0) and presence.hold(b, "I like tea", 0) is None


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def visit(c, screen="office", camera=True, records=None):
    b = presence.Belief(["Alex", "Sam"], records, c, dict(presence.TRIAL))
    b.enter(screen, 0, camera)
    return b


def seen_alex():
    clock = Clock()
    c = presence.Continuity(clock=clock)
    visit(c).observe("face", "Alex", 0)
    return c, clock


def test_restored_identity_is_dated_and_never_renews_or_establishes():
    c, clock = seen_alex()
    for age, expect in ((0, ("Alex", "likely")), (599, ("Alex", "likely")), (601, ("Alex", "tentative")), (3601, ("", "unknown"))):
        clock.t = 1000 + age
        assert level(visit(c), 0) == expect
    assert c.get("office")["seen_at"] == 1000                            # restoring did not refresh it
    clock.t = 1300
    b = visit(c)
    assert "300s ago" in b.note(0)
    b.observe("voice", "Alex", 0)
    assert level(b, 0) == ("Alex", "likely")                             # memory plus one signal is not two signals
    b.observe("face", "Alex", 0)
    assert level(b, 0) == ("Alex", "established") and c.get("office")["seen_at"] == 1300
    assert level(visit(c, "kitchen"), 0) == level(visit(c, camera=False), 0) == ("", "unknown")


def test_observed_changes_end_continuity():
    for change in (lambda b: b.observe("voice", "Sam", 0), lambda b: b.occupants([("Sam", "face")], 0),
                   lambda b: b.heard("that's not me", 0), lambda b: b.heard("my name is Sam", 0)):
        c, _ = seen_alex()
        b = visit(c)
        change(b)
        assert level(b, 0)[0] != "Alex" and level(visit(c), 0)[0] != "Alex"
    c, clock = seen_alex()
    b = visit(c)
    b.occupants([], 0)                                                   # seeing nobody is not a change
    assert level(b, 0) == ("Alex", "likely")
    b.occupants([None], 0)
    assert level(b, 0) == ("Alex", "tentative") and c.get("office")
    clock.t += 10
    b.occupants([None], 10)
    assert level(b, 10) == ("", "unknown") and not c.get("office")


def test_several_occupants_are_explicit():
    c, _ = seen_alex()
    b = visit(c)
    b.occupants([("Alex", "face"), None], 0)
    assert level(b, 0) == ("", "unknown") and not c.get("office")
    assert "several people" in b.note(0) and "Alex, 1 unrecognised" in b.note(0)
    b.observe("voice", "Alex", 1)
    assert "probably Alex" in b.note(1) and not c.get("office")          # who speaks is separate; no continuity in company
    assert "several people" not in b.note(100)


def test_continuity_survives_restart_and_rename(tmp_path):
    r = records(tmp_path)
    visit(presence.Continuity(r), records=r).observe("face", "Alex", 0)
    r.rename(r.resolve("Alex")[0], "Alexandra")
    assert level(visit(presence.Continuity(r), records=r), 0) == ("Alexandra", "likely")
    r.purge(now=10**10)
    assert level(visit(presence.Continuity(r), records=r), 0) == ("", "unknown")


def test_timeouts_are_configurable():
    with patch.dict(os.environ, {"NINA_IDENTITY_CONTINUITY": '{"likely_s": 0, "tentative_s": 0, "idle_reset_s": -5}'}):
        assert presence.config() == dict(presence.TRIAL, likely_s=0, tentative_s=0)
        c, _ = seen_alex()
        b = presence.Belief(continuity=c)
        b.enter("office", 0, True)
        assert level(b, 0) == ("", "unknown")


def test_identity_never_reaches_permissions_or_scheduling():
    live = os.path.join(os.path.dirname(__file__), "..", "live")
    users = [os.path.relpath(os.path.join(d, f), live) for d, _, files in os.walk(live) for f in files
             if f.endswith(".py") and re.search(r"^import presence|^from presence|belief\.", open(os.path.join(d, f)).read(), re.M)]
    assert sorted(users) == ["memory.py", "presence.py", "server.py"]        # tracker, reply server, and what the reply may recall
    start = SERVER.index("One scheduling turn.")
    scheduling = SERVER[start:SERVER.index("tools_mod.schedule_request(self.http, text, who)", start)]
    assert 'getattr(self, "spk"' in scheduling and "belief" not in scheduling


def test_who_is_it_says_only_confirmed_names():
    src = re.search(r"\n    async def say_who\(.*?\n    async def ", SERVER, re.S).group(0)
    assert 'f[0] if f and f[1] == "face" else None' in src
