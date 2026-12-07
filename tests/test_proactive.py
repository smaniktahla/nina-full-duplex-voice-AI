import asyncio
import os
import sys
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
import proactive
from proactive import Dispatcher, in_quiet, match_answer, parse_quiet


class Ep:
    def __init__(self, fail=False):
        self.said, self.fail = [], fail

    async def announce(self, text, iid):
        if self.fail:
            raise RuntimeError("socket closed")
        self.said.append((text, iid))


def run(coro):
    return asyncio.run(coro)


def disp(**eps):
    d = Dispatcher(clock=lambda: 1000.0, local_minute=lambda: 12 * 60)
    for k, v in eps.items():
        d.register(k, v)
    return d


def test_delivers_to_named_and_all():
    a, b = Ep(), Ep()
    d = disp(kiosk=a, desk=b)
    code, r = run(d.announce({"message": "AI2 is back", "target": "kiosk"}))
    assert (code, r["status"], r["delivered_to"]) == (200, "delivered", ["kiosk"]) and a.said and not b.said
    code, r = run(d.announce({"message": "hello"}))
    assert sorted(r["delivered_to"]) == ["desk", "kiosk"]


def test_unavailable_and_dead_endpoint():
    assert run(disp().announce({"message": "x"}))[1]["status"] == "unavailable"
    d = disp(kiosk=Ep(fail=True), desk=Ep())
    r = run(d.announce({"message": "x"}))[1]
    assert r["status"] == "delivered" and r["delivered_to"] == ["desk"]
    assert run(disp(kiosk=Ep()).announce({"message": "x", "target": "nowhere"}))[1]["status"] == "unavailable"


def test_validation():
    d = disp(k=Ep())
    for bad in (None, [], {}, {"message": ""}, {"message": "x" * 501}, {"message": "x", "priority": "urgent"},
                {"message": "x", "expires_s": 0}, {"message": "x", "expires_s": "soon"}, {"message": "x", "target": 5}):
        code, r = run(d.announce(bad))
        assert code == 400 and r["status"] == "invalid", bad


def test_informational_is_never_spoken():
    e = Ep()
    r = run(disp(k=e).announce({"message": "fyi", "priority": "informational"}))[1]
    assert r["status"] == "recorded" and not e.said


def test_idempotency_key_speaks_once():
    e = Ep()
    d = disp(k=e)
    run(d.announce({"message": "x", "id": "pool-1"}))
    r = run(d.announce({"message": "x", "id": "pool-1"}))[1]
    assert r["status"] == "duplicate" and len(e.said) == 1


def test_quiet_hours(monkeypatch):
    assert parse_quiet("22:00-07:00") == (1320, 420) and parse_quiet("junk") is None and parse_quiet("25:00-07:00") is None
    q = parse_quiet("22:00-07:00")
    assert in_quiet(q, 23 * 60) and in_quiet(q, 6 * 60) and not in_quiet(q, 12 * 60) and not in_quiet(q, 7 * 60)
    monkeypatch.setenv("PROACTIVE_QUIET", "22:00-07:00")
    e = Ep()
    d = Dispatcher(clock=lambda: 0.0, local_minute=lambda: 23 * 60)
    d.register("k", e)
    assert run(d.announce({"message": "x"}))[1]["status"] == "suppressed"
    assert run(d.announce({"message": "x", "priority": "high"}))[1]["status"] == "delivered"
    assert run(d.announce({"message": "x", "priority": "critical"}))[1]["status"] == "delivered"


def test_kill_switch_and_test_label(monkeypatch):
    e = Ep()
    d = disp(k=e)
    run(d.announce({"message": "drill", "test": True}))
    assert e.said[0][0] == "This is a test. drill"
    monkeypatch.setenv("PROACTIVE", "0")
    r = run(d.announce({"message": "x"}))[1]
    assert r["status"] == "disabled" and len(e.said) == 1


def test_history_has_no_message_text():
    d = disp(k=Ep())
    run(d.announce({"message": "private household sentence"}))
    assert "private" not in repr(list(d.history))


ANSWERS = [{"id": "yes", "sentences": ["yes", "yes please", "go ahead", "shut it off"]},
           {"id": "no", "sentences": ["no", "not yet", "leave it running"]},
           {"id": "defer", "sentences": ["ask me later", "give it another fifteen minutes"]}]


@pytest.mark.parametrize("said,want", [
    ("Yes.", "yes"), ("yes please", "yes"), ("um, go ahead", "yes"), ("Okay, shut it off, thanks.", "yes"), ("yes yes", "yes"),
    ("No.", "no"), ("not yet", "no"), ("Leave it running.", "no"), ("ask me later", "defer"),
    ("don't shut it off", None), ("do not go ahead", None), ("yes but not yet", None), ("no, shut it off", None),
    ("yesterday", None), ("what time is it", None), ("I said yes to the dress", None), ("", None)])
def test_match_answer(said, want):
    assert match_answer(said, ANSWERS) == want


class Asker:
    def __init__(self, result, gate=None):
        self.result, self.gate, self.asked, self.said = result, gate, [], []

    async def announce(self, text, iid):
        self.said.append(text)

    async def ask(self, text, iid, timeout):
        self.asked.append(text)
        if self.gate:
            await self.gate.wait()
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def q(**kw):
    return dict({"question": "Shut it off?", "answers": ANSWERS, "target": "k"}, **kw)


@pytest.mark.parametrize("result,status,answer", [
    ({"status": "heard", "transcript": "go ahead"}, "answered", "yes"),
    ({"status": "heard", "transcript": "maybe"}, "unmatched", None),
    ({"status": "timeout"}, "timeout", None), ({"status": "cancelled"}, "cancelled", None),
    ({"status": "unavailable", "reason": "disconnected"}, "unavailable", None), (RuntimeError("x"), "error", None)])
def test_ask_statuses(result, status, answer):
    r = run(disp(k=Asker(result)).ask(q()))[1]
    assert (r["status"], r["answer_id"], r["endpoint"]) == (status, answer, "k")


def test_ask_validation_and_targets():
    d = disp(k=Asker({"status": "timeout"}))
    for bad in ({"question": ""}, {"answers": []}, {"answers": [{"id": "a", "sentences": []}]}, {"answers": ANSWERS + ANSWERS},
                {"timeout": 0}, {"timeout": 600}, {"priority": "informational"}):
        assert run(d.ask(q(**bad)))[0] == 400, bad
    assert run(d.ask(q(target="elsewhere")))[1]["status"] == "unavailable"
    assert run(d.ask(q(target="any")))[1]["status"] == "timeout"
    d.register("k2", Asker({"status": "timeout"}))
    assert run(d.ask(q(target="any")))[1]["status"] == "unavailable"


def test_ask_one_at_a_time_and_repeat_id_asks_once():
    async def go():
        gate = asyncio.Event()
        ep = Asker({"status": "heard", "transcript": "yes"}, gate)
        d = disp(k=ep)
        first = asyncio.ensure_future(d.ask(q(id="p1")))
        again = asyncio.ensure_future(d.ask(q(id="p1")))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        other = (await d.ask(q(id="p2")))[1]
        assert other["status"] == "unavailable" and other["reason"] == "busy"
        gate.set()
        a, b = (await first)[1], (await again)[1]
        assert a == b and a["answer_id"] == "yes" and len(ep.asked) == 1
        assert (await d.ask(q(id="p1")))[1] == a and len(ep.asked) == 1       # late repeat: same result, nothing asked
        assert "yes" not in repr([{k: v for k, v in h.items() if k != "status"} for h in d.history])
    run(go())


def test_announce_does_not_talk_over_a_question():
    e = Ep()
    d = disp(k=e)
    d.busy.add("k")
    assert run(d.announce({"message": "x"}))[1]["status"] == "unavailable" and not e.said
    assert run(d.announce({"message": "x", "priority": "critical"}))[1]["status"] == "delivered"


@pytest.mark.parametrize("heard,answers,said", [
    ("yes", ANSWERS, [proactive.ACK_ANSWERED]),
    ("maybe", ANSWERS, [proactive.ACK_UNMATCHED]),
    ("yes", [{"id": "yes", "sentences": ["yes"], "reply": "Okay, turning it off now."}], ["Okay, turning it off now."]),
    ("yes", [{"id": "yes", "sentences": ["yes"], "reply": ""}], [])])
def test_ask_acknowledges_what_it_heard(heard, answers, said):
    ep = Asker({"status": "heard", "transcript": heard})
    run(disp(k=ep).ask(q(answers=answers)))
    assert ep.said == said


def test_no_acknowledgement_without_speech():
    ep = Asker({"status": "timeout"})
    run(disp(k=ep).ask(q()))
    assert ep.said == []


def test_endpoint_names(monkeypatch):
    assert proactive.endpoint_name("screen_a", "10.0.0.1") == "screen_a" and proactive.endpoint_name(None, "10.0.0.2") == "10.0.0.2"
    monkeypatch.setenv("NINA_ENDPOINT_NAMES", '{"screen_a": "office", "10.0.0.2": "den"}')
    assert proactive.endpoint_name("screen_a", "10.0.0.1") == "office" and proactive.endpoint_name(None, "10.0.0.2") == "den"
    for bad in ("junk", "[1]"):
        monkeypatch.setenv("NINA_ENDPOINT_NAMES", bad)
        assert proactive.endpoint_name("screen_a", "x") == "screen_a"


def test_second_client_with_same_name_is_not_forgotten():
    a, b = Ep(), Ep()
    d = disp()
    d.register("k", a)
    d.register("k", b)
    d.unregister("k", b)
    assert d.endpoints["k"] is a
    d.unregister("k", a)
    assert "k" not in d.endpoints
