"""Proactive announcements: Home Assistant (or any trusted script) asks a connected Nina Live endpoint to speak, with no wake word.

A-02 of the Nina Proactive Intelligence epic. Announcements only: no listening window is opened (questions are the next PR).

Contract, POST /api/proactive/announce (service token or admin; X-Nina-CSRF: 1 as for every state-changing call):
    {"message": "...", "target": "<endpoint id>" | "all", "priority": "informational|routine|high|critical",
     "id": "<idempotency key, optional>", "expires_s": 300, "test": false}
Reply: {"interaction_id", "status", "delivered_to": [...]}; status is one of
    delivered | recorded | duplicate | unavailable | suppressed | disabled | invalid
An endpoint id is the screen the client declared (kiosk) or its peer address; GET /api/proactive/endpoints lists them.

Rules: informational is recorded, never spoken. Quiet hours (PROACTIVE_QUIET="22:00-07:00", local time) suppress routine; high and
critical still speak. Critical alerts must never depend on this path (see the epic): this is a convenience layer, HA's own
notifications stay the guarantee. PROACTIVE=0 turns the whole thing off (rollback flag). Message text is never written to the log.
"""
import os
import time
import uuid
from collections import deque

PRIORITIES = ("informational", "routine", "high", "critical")
MAX_MESSAGE = 500
MAX_EXPIRES_S = 3600
HISTORY = 200


def enabled():
    return os.environ.get("PROACTIVE", "1") != "0"


def parse_quiet(spec):
    """'22:00-07:00' -> (start_min, end_min); empty/invalid -> None."""
    try:
        a, b = (spec or "").split("-")
        (h1, m1), (h2, m2) = (int(x) for x in a.split(":")), (int(x) for x in b.split(":"))
        if not (0 <= h1 < 24 and 0 <= h2 < 24 and 0 <= m1 < 60 and 0 <= m2 < 60):
            return None
        return h1 * 60 + m1, h2 * 60 + m2
    except Exception:                                                     # noqa: BLE001
        return None


def in_quiet(quiet, minute_of_day):
    if not quiet or quiet[0] == quiet[1]:
        return False
    s, e = quiet
    return s <= minute_of_day < e if s < e else (minute_of_day >= s or minute_of_day < e)


class Dispatcher:
    def __init__(self, clock=time.monotonic, local_minute=None):
        self.endpoints = {}                                              # id -> object with async announce(text, interaction_id)
        self.seen = {}                                                   # idempotency key -> (expiry, reply)
        self.history = deque(maxlen=HISTORY)                             # metadata only, never the message text
        self.clock = clock
        self.local_minute = local_minute or (lambda: time.localtime().tm_hour * 60 + time.localtime().tm_min)

    def register(self, endpoint_id, session):
        self.endpoints[endpoint_id] = session

    def unregister(self, endpoint_id, session):
        if self.endpoints.get(endpoint_id) is session:
            del self.endpoints[endpoint_id]

    def _record(self, reply, priority, target, test):
        self.history.append({"at": time.time(), "interaction_id": reply["interaction_id"], "status": reply["status"],
                             "priority": priority, "target": target, "test": test})
        return reply

    async def announce(self, body):
        """Returns (http_status, reply). Never raises on bad input."""
        if not isinstance(body, dict):
            return 400, {"status": "invalid", "error": "body must be a JSON object"}
        iid = str(body.get("id") or uuid.uuid4().hex[:12])
        message, priority, target = body.get("message"), body.get("priority", "routine"), body.get("target", "all")
        test = bool(body.get("test", False))
        err = None
        if not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE:
            err = "message must be 1-%d characters" % MAX_MESSAGE
        elif priority not in PRIORITIES:
            err = "priority must be one of " + ", ".join(PRIORITIES)
        elif not isinstance(target, str) or not target:
            err = "target must be an endpoint id or 'all'"
        else:
            try:
                expires = float(body.get("expires_s", 300))
                if not 0 < expires <= MAX_EXPIRES_S:
                    raise ValueError
            except (TypeError, ValueError):
                err = "expires_s must be between 0 and %d" % MAX_EXPIRES_S
        if err:
            return 400, {"interaction_id": iid, "status": "invalid", "error": err}
        if not enabled():
            return 200, self._record({"interaction_id": iid, "status": "disabled", "delivered_to": []}, priority, target, test)
        now = self.clock()
        self.seen = {k: v for k, v in self.seen.items() if v[0] > now}
        if body.get("id") and iid in self.seen:                          # same key within its window: report the first outcome, speak nothing
            return 200, dict(self.seen[iid][1], status="duplicate", delivered_to=[])
        if priority == "informational":
            reply = {"interaction_id": iid, "status": "recorded", "delivered_to": []}
        elif priority == "routine" and in_quiet(parse_quiet(os.environ.get("PROACTIVE_QUIET", "")), self.local_minute()):
            reply = {"interaction_id": iid, "status": "suppressed", "reason": "quiet_hours", "delivered_to": []}
        else:
            ids = list(self.endpoints) if target in ("all", "any") else [target] if target in self.endpoints else []
            text = ("This is a test. " if test else "") + message.strip()
            done = []
            for eid in ids:
                try:
                    await self.endpoints[eid].announce(text, iid)
                    done.append(eid)
                except Exception:                                        # noqa: BLE001  one dead endpoint must not hide the others
                    pass
            reply = {"interaction_id": iid, "status": "delivered" if done else "unavailable", "delivered_to": done}
        if body.get("id"):
            self.seen[iid] = (now + expires, reply)
        return 200, self._record(reply, priority, target, test)


DISPATCHER = Dispatcher()
