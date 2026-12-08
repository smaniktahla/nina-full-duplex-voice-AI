"""Phone notification policy for proactive messages. No Home Assistant imports, so it is testable on its own.

It runs in Home Assistant, not in Nina, so a phone alert still goes out when Nina or its host is down.

    informational  never pushed
    routine        pushed only if voice did not get there (or, for a question, got no clear answer)
    high           pushed at once, alongside voice, whatever voice does
    critical       as high, on its own notification channel

Quiet-hours "suppressed" and repeat "duplicate" replies are never pushed. A phone cannot answer a question: a push only
tells you about it, so it never adds an answer_id.
"""
import asyncio
import time

AT_ONCE = ("high", "critical")
NOT_REACHED = {"unavailable", "error", "disabled"}
NOT_ANSWERED = NOT_REACHED | {"timeout", "unmatched", "cancelled"}
SEND_TIMEOUT_S = 10
DEDUP_S = 900


def service_name(value):
    return str(value).strip().removeprefix("notify.")


def payload(kind, data, priority, status=None):
    text = data["message" if kind == "announce" else "question"]
    if data.get("test"):
        text = "This is a test. " + text
    title = "Nina" if kind == "announce" else "Nina asked, no clear answer" if status in NOT_ANSWERED else "Nina asked"
    extra = {}
    if data.get("id"):
        extra["tag"] = "nina-%s" % data["id"]                          # a resend replaces the notification instead of stacking
    if priority in AT_ONCE:
        extra.update(ttl=0, priority="high")
    if priority == "critical":
        extra.update(channel="Nina critical", importance="high")
    return {"title": title, "message": text, "data": extra}


class PhoneFallback:
    def __init__(self, send, recipients=(), clock=time.monotonic):
        self.send, self.recipients, self.clock = send, [service_name(r) for r in recipients], clock   # send(service, payload)
        self.sent = {}                                                 # interaction id -> expiry

    async def _push(self, recipients, message, key, window):
        now = self.clock()
        self.sent = {k: v for k, v in self.sent.items() if v > now}
        if not recipients or (key and key in self.sent):
            return {"notified": []}
        if key:
            self.sent[key] = now + window                              # claimed before sending, so a concurrent repeat is quiet

        async def one(name):
            try:
                await asyncio.wait_for(self.send(name, message), SEND_TIMEOUT_S)
                return True
            except Exception:                                          # noqa: BLE001  one dead phone must not hide the others
                return False
        ok = await asyncio.gather(*(one(r) for r in recipients))
        out = {"notified": [r for r, good in zip(recipients, ok) if good]}
        if not all(ok):
            out["notify_failed"] = [r for r, good in zip(recipients, ok) if not good]
        if key and not out["notified"]:
            self.sent.pop(key, None)                                   # nothing arrived: let the caller try again
        return out

    async def deliver(self, kind, data, voice):
        """kind is "announce" or "ask"; voice(body) calls Nina. Returns Nina's reply plus "notified"."""
        body = {k: v for k, v in data.items() if k != "notify"}
        recipients = [service_name(r) for r in data["notify"]] if "notify" in data else self.recipients
        priority = data.get("priority", "routine")
        key = "%s:%s" % (kind, data["id"]) if data.get("id") else None
        window = float(data.get("expires_s", DEDUP_S))
        if priority in AT_ONCE:
            early = asyncio.ensure_future(self._push(recipients, payload(kind, data, priority), key, window))
            reply = await voice(body)
            reply.update(await early)
            return reply
        reply = await voice(body)
        missed = NOT_ANSWERED if kind == "ask" else NOT_REACHED
        if priority == "routine" and reply.get("status") in missed:
            reply.update(await self._push(recipients, payload(kind, data, priority, reply["status"]), key, window))
        else:
            reply["notified"] = []
        return reply
