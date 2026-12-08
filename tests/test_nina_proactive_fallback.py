"""Phone notification policy: who gets pushed, when, and never twice."""
import asyncio
import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "ha", "custom_components", "nina_proactive"))
from fallback import PhoneFallback                                       # noqa: E402


def run(kind, status, dead=(), recipients=("notify.phone",), **data):
    pushed = []

    async def send(name, message):
        if name in dead:
            raise RuntimeError("down")
        pushed.append((name, message))

    async def voice(body):
        assert "notify" not in body
        return {"status": status}

    data.setdefault("message" if kind == "announce" else "question", "hello")
    reply = asyncio.run(PhoneFallback(send, recipients).deliver(kind, data, voice))
    return reply, pushed


def test_routine_pushes_only_when_voice_missed():
    assert run("announce", "delivered")[1] == []
    assert run("announce", "unavailable")[1][0][0] == "phone"
    assert run("ask", "answered")[1] == []
    for status in ("timeout", "unmatched", "unavailable", "error"):
        assert run("ask", status)[1][0][1]["title"] == "Nina asked, no clear answer"
    for status in ("suppressed", "duplicate", "invalid"):
        assert run("announce", status)[1] == []
    assert run("announce", "unavailable", priority="informational")[1] == []


def test_high_and_critical_always_push():
    reply, pushed = run("announce", "delivered", priority="high")
    assert reply["notified"] == ["phone"] and pushed[0][1]["data"] == {"ttl": 0, "priority": "high"}
    pushed = run("ask", "answered", priority="critical", id="x", test=True)[1]
    assert pushed[0][1]["message"] == "This is a test. hello"
    assert pushed[0][1]["data"]["channel"] == "Nina critical" and pushed[0][1]["data"]["tag"] == "nina-x"


def test_per_call_recipients_and_failures():
    assert run("announce", "error", notify=[])[1] == []
    assert run("announce", "error", recipients=())[0]["notified"] == []
    reply, pushed = run("announce", "error", dead=("a",), notify=["a", "notify.b"])
    assert (reply["notified"], reply["notify_failed"], [p[0] for p in pushed]) == (["b"], ["a"], ["b"])


def test_push_does_not_wait_for_voice_and_never_repeats():
    async def go():
        pushed = []

        async def send(name, message):
            pushed.append(name)

        async def slow(body):
            await asyncio.sleep(0.05)
            assert pushed, "the high-priority push must not wait for Nina"
            return {"status": "unavailable"}

        f = PhoneFallback(send, ["p"])
        data = {"message": "m", "priority": "high", "id": "same"}
        assert (await f.deliver("announce", data, slow))["notified"] == ["p"]
        assert (await f.deliver("announce", data, slow))["notified"] == []
        assert pushed == ["p"]
    asyncio.run(go())


def test_a_push_that_failed_can_be_retried():
    async def go():
        up = []

        async def send(name, message):
            if not up:
                raise RuntimeError("down")

        async def voice(body):
            return {"status": "unavailable"}

        f = PhoneFallback(send, ["p"])
        data = {"message": "m", "id": "r"}
        assert (await f.deliver("announce", data, voice))["notified"] == []
        up.append(1)
        assert (await f.deliver("announce", data, voice))["notified"] == ["p"]
    asyncio.run(go())
