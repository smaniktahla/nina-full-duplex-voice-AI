"""Who Nina currently believes she is talking to, for one interaction.

Each signal (voice, face, weak face, spoken introduction, answer to "Are you X?") is kept with its strength and age. Consistent
observations strengthen a name, other names and corrections weaken it, everything fades, and the whole belief is dropped when the
interaction ends. This is information for the conversation only: it never grants permissions, and nothing here is a profile.
Facts heard while the identity is not established are kept apart, attributed to the interaction. See docs/identity.md."""
import json
import os
import re
import time
import uuid

# source -> (strength of one observation, most that repeating it can reach, half-life in seconds)
SIGNALS = {"face": (0.6, 0.75, 60), "face_weak": (0.25, 0.5, 60), "voice": (0.6, 0.75, 120),
           "intro": (0.7, 0.75, 600), "confirm": (0.9, 0.95, 600)}
LABELS = {"face": "camera", "face_weak": "camera, weak", "voice": "voice", "intro": "they said so", "confirm": "they confirmed it"}
IDLE_RESET_S = 120              # silence this long: the next words may be someone else's
ESTABLISHED, LIKELY, TENTATIVE = 0.8, 0.5, 0.2
NOT_NAMES = {"a", "an", "the", "so", "not", "just", "also", "going", "here", "fine", "good", "back", "sorry", "what", "that", "it"}
PERSONAL = re.compile(r"\b(i|i'm|im|i've|my|me|mine|user|user's|speaker|speaker's)\b", re.I)
KEEP_DAYS, KEEP_N = 30, 60
STORE = os.path.expanduser(os.environ.get("NINA_PROVISIONAL_FILE", "~/.local/share/nina/provisional_memories.json"))


def clean(name):
    return " ".join(re.sub(r"[^\w .'-]", " ", name or "").split())[:40]


class Belief:
    def __init__(self, known=()):
        self.known = {n.casefold(): n for n in (clean(k) for k in known) if n}
        self.interaction = uuid.uuid4().hex[:12]
        self.signals = {}           # name.casefold() -> {source: (value, t)}
        self.shown = {}             # name.casefold() -> display name
        self.denied = set()
        self.asked = None           # (name.casefold(), t): Nina asked "Are you X?"
        self.asked_ever = set()
        self.last_heard = None

    def _value(self, key, source, t):
        value, then = self.signals.get(key, {}).get(source, (0.0, t))
        return value * 0.5 ** (max(0.0, t - then) / SIGNALS[source][2])

    def observe(self, source, name, t):
        name = clean(name)
        key = name.casefold()
        if not key:
            return
        if source in ("intro", "confirm"):
            self.denied.discard(key)                                        # their own later word overrides an earlier "no"
        elif key in self.denied:
            return
        step, cap, _ = SIGNALS[source]
        for other, sources in self.signals.items():                         # evidence for this name counts against the others
            if other != key:
                weight = 0.7 if source in ("intro", "confirm") else 0.4       # what someone says outweighs one sensor reading
                for s in sources:
                    sources[s] = (self._value(other, s, t) * (1 - weight * step), sources[s][1])
        value = 1 - (1 - self._value(key, source, t)) * (1 - step)
        self.shown[key] = self.known.get(key) or name[:1].upper() + name[1:]
        self.signals.setdefault(key, {})[source] = (min(cap, value), t)

    def deny(self, name, t):
        key = clean(name).casefold()
        if key:
            self.signals.pop(key, None)
            self.denied.add(key)

    def assess(self, t):
        """dict(name, level, score, sources=[(source, age_s)], other). level: established | likely | tentative | conflict | unknown."""
        ranked = []
        for key, sources in self.signals.items():
            values = {s: self._value(key, s, t) for s in sources}
            miss = 1.0
            for v in values.values():
                miss *= 1 - v
            ranked.append((1 - miss, key, values))
        ranked.sort(key=lambda r: -r[0])
        none = {"name": "", "level": "unknown", "score": 0.0, "sources": [], "other": ""}
        if not ranked or ranked[0][0] < TENTATIVE:
            return none
        score, key, values = ranked[0]
        if len(ranked) > 1 and ranked[1][0] >= max(TENTATIVE, 0.6 * score):
            return dict(none, level="conflict", name=self.shown[key], other=self.shown[ranked[1][1]], score=score)
        families = {s.split("_")[0] for s, v in values.items() if v >= TENTATIVE}
        if score >= ESTABLISHED and (len(families) > 1 or values.get("confirm", 0) >= LIKELY):
            level = "established"
        else:
            level = "likely" if score >= LIKELY else "tentative"
        sources = [(s, int(t - self.signals[key][s][1])) for s, v in values.items() if v >= 0.1]
        return {"name": self.shown[key], "level": level, "score": score, "sources": sources, "other": ""}

    def heard(self, text, t):
        """Take in what was just said: introductions, corrections and the answer to "Are you X?"."""
        if self.last_heard is not None and t - self.last_heard > IDLE_RESET_S:
            self.signals, self.denied, self.asked, self.asked_ever = {}, set(), None, set()
            self.interaction = uuid.uuid4().hex[:12]
        self.last_heard = t
        said = " ".join((text or "").replace("\u2019", "'").split()).casefold()
        if self.asked:
            key, when = self.asked
            self.asked = None                                               # only the very next words answer the question
            if t - when < 45 and re.match(r"(yes|yeah|yep|yup|correct|that's me|that's right|i am|it is)\b", said):
                self.observe("confirm", self.shown.get(key, key), t)
            elif t - when < 45 and re.match(r"(no|nope)\b", said):
                self.deny(key, t)
        for m in re.finditer(r"\b(?:i'm not|i am not|my name is not|my name isn't|this is not|this isn't) (\w+)", said):
            self.deny(m.group(1), t)
        if re.search(r"\b(that's not me|that isn't me|wrong person|not my name)\b", said):
            current = self.assess(t)["name"]
            self.deny(current, t)
        for m in re.finditer(r"\bmy name(?: is|'s) (\w+)", said):
            if m.group(1) not in NOT_NAMES:
                self.observe("intro", m.group(1), t)
        for m in re.finditer(r"\b(?:i'm|i am|it's|this is|call me) (\w+)", said):
            if m.group(1) in self.known:                                    # "I'm tired" is not an introduction
                self.observe("intro", m.group(1), t)

    def nina_said(self, text, t):
        m = re.search(r"\bare you (\w+)\s*\?", text or "", re.I)
        if m and (m.group(1).casefold() in self.shown or m.group(1).casefold() in self.known):
            self.asked = (m.group(1).casefold(), t)
            self.asked_ever.add(m.group(1).casefold())

    def note(self, t):
        """The line the reply model is given, or "" when there is nothing to say."""
        a = self.assess(t)
        name, other = a["name"], a["other"]
        tail = "Never treat this as permission or proof."
        if a["level"] == "unknown":
            return ""
        if a["level"] == "conflict":
            return ("{identity: unclear, the person speaking could be %s or %s. Do not use either name. If the answer depends on who "
                    "they are, ask who you are talking to. %s}" % (name, other, tail))
        basis = ", ".join("%s %ds ago" % (LABELS[s], age) for s, age in a["sources"])
        if a["level"] == "established":
            how = "the person speaking is %s. Address them by name when natural, for example 'Hi %s'" % (name, name)
        elif a["level"] == "likely":
            how = "the person speaking is probably %s. You may greet them by name" % name
        else:
            how = "the person speaking might be %s. Do not use the name unprompted" % name
        if a["level"] != "established":
            if name.casefold() in self.asked_ever:
                how += ". You already asked whether they are %s; do not ask again" % name
            else:
                how += (". Ask 'Are you %s?' only if the answer really depends on who they are (their calendar, their things, personal "
                        "facts); for ordinary talk just answer" % name)
        return "{identity: %s (based on: %s). %s}" % (how, basis, tail)


def is_personal(fact, known=()):
    """About a person (so it needs to know which one), as opposed to a household fact like a bin day."""
    words = set(re.findall(r"\w+", (fact or "").casefold()))
    return bool(PERSONAL.search(fact or "")) or any(k.casefold() in words for k in known)


def load_provisional(path=None):
    try:
        return [e for e in json.load(open(path or STORE)) if time.time() - e["at"] < KEEP_DAYS * 86400]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def save_provisional(entries, path=None):
    path = path or STORE
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(entries[-KEEP_N:], f, indent=1)


def hold(belief, fact, t, path=None):
    """Keep a fact heard from someone not yet established, attributed to this interaction and to what was believed then."""
    a = belief.assess(t)
    save_provisional(load_provisional(path) + [{"fact": fact[:300], "at": time.time(), "interaction": belief.interaction,
                                                "believed": a["name"] if a["level"] != "conflict" else "", "level": a["level"],
                                                "sources": [s for s, _ in a["sources"]]}], path)


def release(belief, t, path=None):
    """Once the identity is established, hand back this interaction's held facts that can only be theirs; the rest stay held."""
    a = belief.assess(t)
    if a["level"] != "established":
        return []
    others = len(belief.shown) > 1                                          # someone else was considered: exact attribution only
    keep, out = [], []
    for e in load_provisional(path):
        mine = e["interaction"] == belief.interaction and (e["believed"] == a["name"] or (not e["believed"] and not others))
        (out if mine else keep).append(e)
    if out:
        save_provisional(keep, path)
    return [attributed(e["fact"], a["name"]) for e in out]


def attributed(fact, name):
    return fact if name.casefold() in fact.casefold() else "%s (said by %s)" % (fact, name)
