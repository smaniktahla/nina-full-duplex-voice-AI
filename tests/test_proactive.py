import asyncio
import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
import proactive
from proactive import Dispatcher, in_quiet, parse_quiet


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
