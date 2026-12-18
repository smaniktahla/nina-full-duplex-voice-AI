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


def test_uncertain_memories_stay_with_the_interaction(tmp_path):
    path = str(tmp_path / "held.json")
    assert presence.is_personal("The user rides a motorcycle") and presence.is_personal("Sam likes tea", ["Sam"])
    assert not presence.is_personal("The bins go out on Tuesday", ["Sam"])
    old = belief()
    presence.hold(old, "My favourite colour is green", 0, path)
    b = belief()
    b.observe("voice", "Alex", 0)
    presence.hold(b, "My bike is red", 0, path)
    assert presence.release(b, 0, path) == []                            # likely is not enough
    b.observe("face", "Alex", 1)
    assert presence.release(b, 1, path) == ["My bike is red (said by Alex)"]
    assert [e["interaction"] for e in presence.load_provisional(path)] == [old.interaction]
    assert os.stat(path).st_mode & 0o777 == 0o600
    mixed = belief()
    mixed.observe("voice", "Sam", 0)
    presence.hold(mixed, "I am allergic to nuts", 0, path)
    mixed.heard("I'm Alex", 1)
    mixed.observe("face", "Alex", 2)
    assert presence.release(mixed, 2, path) == []                        # heard from someone believed to be Sam


def test_identity_never_reaches_permissions_or_scheduling():
    live = os.path.join(os.path.dirname(__file__), "..", "live")
    users = [os.path.relpath(os.path.join(d, f), live) for d, _, files in os.walk(live) for f in files
             if f.endswith(".py") and re.search(r"^import presence|^from presence|belief\.", open(os.path.join(d, f)).read(), re.M)]
    assert sorted(users) == ["presence.py", "server.py"]                     # the tracker itself and the reply server
    start = SERVER.index("One scheduling turn.")
    scheduling = SERVER[start:SERVER.index("tools_mod.schedule_request(self.http, text, who)", start)]
    assert 'getattr(self, "spk"' in scheduling and "belief" not in scheduling
