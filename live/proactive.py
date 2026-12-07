"""Proactive announcements: Home Assistant (or any trusted script) asks a connected Nina Live endpoint to speak, with no wake word.

Part of the Nina Proactive Intelligence epic: announcements (A-02) and structured questions (A-03).

Contract, POST /api/proactive/announce (service token or admin; X-Nina-CSRF: 1 as for every state-changing call):
    {"message": "...", "target": "<endpoint id>" | "all", "priority": "informational|routine|high|critical",
     "id": "<idempotency key, optional>", "expires_s": 300, "test": false}
Reply: {"interaction_id", "status", "delivered_to": [...]}; status is one of
    delivered | recorded | duplicate | unavailable | suppressed | disabled | invalid
An endpoint id is the screen the client declared (kiosk) or its peer address, renamed by NINA_ENDPOINT_NAMES (private JSON,
{"<screen id or peer address>": "<name>"}) so a name can follow the room without touching dashboard screen ids.
GET /api/proactive/endpoints lists them.

POST /api/proactive/ask (same auth) speaks a question, opens one bounded listening window and replies when it closes:
    {"question": "...", "target": "<endpoint id>", "timeout": 15, "priority": "routine|high|critical", "id": "...", "test": false,
     "answers": [{"id": "yes", "sentences": ["yes", "go ahead"]}, ...]}
Reply: {"interaction_id", "status", "answer_id", "transcript", "endpoint"}; status is answered | timeout | unmatched | unavailable |
cancelled | error | duplicate-safe repeats of those | suppressed | disabled | invalid. Only "answered" ever carries an answer_id: silence,
ambiguity and failures authorize nothing.
After a heard utterance Nina acknowledges it out loud: the matched answer's optional "reply", else ACK_ANSWERED; ACK_UNMATCHED when it
matched nothing. The acknowledgement only says it was heard, never that anything was done (the caller reports outcomes). Matching is deterministic (no model). Repeating an id returns the first result and asks nothing.

Rules: informational is recorded, never spoken. Quiet hours (PROACTIVE_QUIET="22:00-07:00", local time) suppress routine; high and
critical still speak. Critical alerts must never depend on this path (see the epic): this is a convenience layer, HA's own
notifications stay the guarantee. PROACTIVE=0 turns the whole thing off (rollback flag). Message text is never written to the log.
"""
import asyncio
import json
import os
import re
import time
import uuid
from collections import deque

PRIORITIES = ("informational", "routine", "high", "critical")
MAX_MESSAGE = 500
MAX_EXPIRES_S = 3600
HISTORY = 200
MAX_TIMEOUT_S = 60
ACK_ANSWERED = "Okay, got it."
ACK_UNMATCHED = "Sorry, I didn't understand that, so I'm not doing anything."
RESULT_TTL_S = 900
NEGATIONS = {"no", "not", "dont", "never", "nope", "stop", "cancel", "wait"}
FILLERS = {"um", "uh", "hmm", "well", "oh", "okay", "ok", "nina", "hey", "please", "thanks", "thank", "you"}


def words(text):
    return [w for w in re.sub(r"[^a-z0-9 ]", "", str(text).lower().replace("-", " ")).split() if w]


def match_answer(transcript, answers):
    """The one answer id the transcript clearly means, else None. A sentence matches when it is the whole utterance apart from filler
    words, so "yes but not yet" or "don't shut it off" never count as the "yes" / "shut it off" they contain."""
    said = words(transcript)
    hits = set()
    for a in answers:
        for sentence in a["sentences"]:
            want = words(sentence)
            if not want:
                continue
            for i in range(len(said) - len(want) + 1):
                if said[i:i + len(want)] == want:
                    rest = said[:i] + said[i + len(want):]
                    if all(w in FILLERS or w in want for w in rest) and not (NEGATIONS & set(rest) - set(want)):
                        hits.add(a["id"])
    return hits.pop() if len(hits) == 1 else None


def valid_answers(answers):
    return (isinstance(answers, list) and 0 < len(answers) <= 10 and all(
        isinstance(a, dict) and isinstance(a.get("id"), str) and a["id"] and isinstance(a.get("sentences"), list)
        and 0 < len(a["sentences"]) <= 30 and isinstance(a.get("reply", ""), str) and len(a.get("reply", "")) <= MAX_MESSAGE and all(isinstance(x, str) and words(x) for x in a["sentences"]) for a in answers)
        and len({a["id"] for a in answers}) == len(answers))


def enabled():
    return os.environ.get("PROACTIVE", "1") != "0"


def endpoint_name(screen, peer):
    """The declared screen wins over the peer address; either may be given a friendlier name."""
    try:
        names = json.loads(os.environ.get("NINA_ENDPOINT_NAMES", "") or "{}")
        names = names if isinstance(names, dict) else {}
    except ValueError:
        names = {}
    key = screen or peer
    return str(names.get(key) or key)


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
        self._same_id = {}                                               # id -> every session registered under it, newest last
        self.seen = {}                                                   # idempotency key -> (expiry, reply)
        self.history = deque(maxlen=HISTORY)                             # metadata only, never the message text
        self.asks = {}                                                   # idempotency key -> (expiry, task)
        self.busy = set()                                                # endpoint ids with a question open
        self.clock = clock
        self.local_minute = local_minute or (lambda: time.localtime().tm_hour * 60 + time.localtime().tm_min)

    def register(self, endpoint_id, session):
        self._same_id.setdefault(endpoint_id, []).append(session)
        self.endpoints[endpoint_id] = session                            # newest wins (a reconnect before the old socket dies)

    def unregister(self, endpoint_id, session):
        left = [s for s in self._same_id.get(endpoint_id, []) if s is not session]
        if left:                                                          # another client with this name is still connected
            self._same_id[endpoint_id], self.endpoints[endpoint_id] = left, left[-1]
        else:
            self._same_id.pop(endpoint_id, None)
            self.endpoints.pop(endpoint_id, None)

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
            if priority != "critical":                                  # never talk over an open question
                ids = [i for i in ids if i not in self.busy]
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

    async def ask(self, body):
        """Returns (http_status, reply). Blocks until the interaction ends."""
        if not isinstance(body, dict):
            return 400, {"status": "invalid", "error": "body must be a JSON object"}
        iid = str(body.get("id") or uuid.uuid4().hex[:12])
        question, answers = body.get("question"), body.get("answers")
        priority, target = body.get("priority", "routine"), body.get("target", "any")
        test, err = bool(body.get("test", False)), None
        try:
            timeout = float(body.get("timeout", 15))
        except (TypeError, ValueError):
            timeout = 0
        if not isinstance(question, str) or not question.strip() or len(question) > MAX_MESSAGE:
            err = "question must be 1-%d characters" % MAX_MESSAGE
        elif not valid_answers(answers):
            err = "answers must be 1-10 of {id, sentences[]} with unique ids"
        elif priority not in PRIORITIES[1:]:
            err = "priority must be one of " + ", ".join(PRIORITIES[1:])
        elif not 0 < timeout <= MAX_TIMEOUT_S:
            err = "timeout must be between 0 and %d" % MAX_TIMEOUT_S
        elif not isinstance(target, str) or not target:
            err = "target must be an endpoint id"
        if err:
            return 400, {"interaction_id": iid, "status": "invalid", "error": err}
        now = self.clock()
        self.asks = {k: v for k, v in self.asks.items() if v[0] > now or not v[1].done()}
        if iid not in self.asks:
            task = asyncio.ensure_future(self._ask(iid, question.strip(), answers, timeout, priority, target, test))
            self.asks[iid] = (now + RESULT_TTL_S, task)
        # shield: a caller that gives up must not cancel the question being asked
        return 200, await asyncio.shield(self.asks[iid][1])

    async def _ask(self, iid, question, answers, timeout, priority, target, test):
        def done(status, endpoint=None, answer_id=None, transcript="", **extra):
            reply = dict({"interaction_id": iid, "status": status, "answer_id": answer_id, "transcript": transcript,
                          "endpoint": endpoint}, **extra)
            return self._record(reply, priority, target, test)
        if not enabled():
            return done("disabled")
        if priority == "routine" and in_quiet(parse_quiet(os.environ.get("PROACTIVE_QUIET", "")), self.local_minute()):
            return done("suppressed", reason="quiet_hours")
        # a question goes to exactly one place; "any" is only unambiguous when one endpoint is connected
        eid = next(iter(self.endpoints)) if target == "any" and len(self.endpoints) == 1 else target
        if eid not in self.endpoints:
            return done("unavailable", reason="no_endpoint")
        if eid in self.busy:
            return done("unavailable", eid, reason="busy")
        self.busy.add(eid)
        try:
            text = ("This is a test. " if test else "") + question
            r = await self.endpoints[eid].ask(text, iid, timeout)
            if r["status"] != "heard":
                return done(r["status"], eid, **({"reason": r["reason"]} if r.get("reason") else {}))
            answer = match_answer(r["transcript"], answers)
            ack = next((a.get("reply", ACK_ANSWERED) for a in answers if a["id"] == answer), ACK_UNMATCHED)
            if ack:                                                       # "reply": "" keeps that answer silent
                try:
                    await self.endpoints[eid].announce(ack, iid)
                except Exception:                                        # noqa: BLE001  the answer still counts if the ack fails
                    pass
            return done("answered" if answer else "unmatched", eid, answer, r["transcript"])
        except Exception:                                                # noqa: BLE001
            return done("error", eid)
        finally:
            self.busy.discard(eid)


DISPATCHER = Dispatcher()
