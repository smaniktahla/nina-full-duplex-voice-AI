"""Navigation requests for the voice assistant: "how long to X", "when should I leave", "send it to my phone".

Same contract as home_ops (result.ToolResult, honest speech, no side effect claimed that wasn't observed). Nothing here chooses a service or an entity:

  * ETA comes from the Google Routes API (computeRoutes, DRIVE, TRAFFIC_AWARE). The destination is passed as an address string and Google resolves it;
    there is no place-search step yet, so a vague name returns Google's best guess, not an AMBIGUOUS question (known limit, see PIPELINE.md).
  * "when should I leave" = event start - ETA - buffer (default 10 min). A future departure is a prediction and is spoken as "typically".
  * "send it to my phone" hands the destination to a caller-supplied `notify(title, message, app_uri, web_uri)` (the caller owns HA service calls). A tap on the
    notification opens turn-by-turn navigation. There is no read-back, so the best this can be is UNVERIFIED; it is never auto-retried.

I/O is injected so the module is pure and testable: `post_json(url, headers, body) -> (http_status, dict)` and `notify`. Telemetry carries durations and
a result code only: no destination text, no street address, no coordinates.
"""

from __future__ import annotations

import datetime as dt
import difflib
import math
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from . import route_store as rs
from .result import Status, ToolResult

ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
PLACES_URL = "https://places.googleapis.com/v1/places:searchText"
PLACES_MASK = "places.displayName,places.formattedAddress,places.location"
PLACES_RADIUS_M = 30000.0
FIELD_MASK = "routes.duration,routes.staticDuration,routes.distanceMeters"      # leave-by: just the numbers
OFFER = " Want me to show it on the kitchen screen?"
DEFAULT_BUFFER_MIN = 10
CTX_TTL_S = 600.0

PostJson = Callable[[str, dict, dict], Awaitable[tuple]]
Notify = Callable[[str, str, str, str], Awaitable[bool]]          # (title, message, tap -> Maps app, button -> web link)


@dataclass
class NavContext:
    """What the previous turns established. `destination`/`event_start` are normally the next calendar event with a location."""
    destination: str = ""
    event_start: dt.datetime | None = None          # timezone-aware
    title: str = ""                                 # the calendar event's title (spoken back, never logged)
    t: float = 0.0                                  # monotonic time it was set (the caller expires it after CTX_TTL_S)


@dataclass
class NavConfig:
    api_key: str
    home: tuple                                     # (lat, lng) of zone.home; the origin for every route
    buffer_min: int = DEFAULT_BUFFER_MIN
    notify: Notify | None = None
    post_json: PostJson | None = None
    use_places: bool = False                        # look a named place up with Google Places (near home) instead of handing Routes a bare name; falls back to the name if Places refuses
    region: str = ""                                # the household's own area ("VA"): appended to a bare place name so "Skyzone Springfield" is not Springfield, Missouri
    places: dict = field(default_factory=dict)      # the household's frequent destinations {"Canonical Name": "search text for Google" ("" = the name itself)}
    store: "rs.RouteStore | None" = None            # when set, an ETA answer also keeps the full route (polyline, steps, alternates) as the ACTIVE route
    offer_display: bool = False                     # True when a display exists: the ETA answer ends by offering to show the route there
    extra: dict = field(default_factory=dict)


# ----------------------------------------------------------------------------------------------- parsing (pure)
# Cues that a sentence is about getting somewhere. STRONG cues are navigational on their own ("directions", "navigate", "take me", "traffic", "get to"); WEAK cues
# ("how long", "how far", "how many miles", "is X far") are also asked about eggs and the sun, so they need a destination that looks like a place (see `place_ok`).
_STRONG = re.compile(r"(?i)\b(directions?|navigate|navigation|take me|route|traffic|commute|eta|drive time|travel time|(?:the )?drive|driving|how do i get|fastest way|quickest way|best way|"
                     r"get(?:ting)? to|trip|ride|arrive)\b")
_WEAK = re.compile(r"(?i)\b(how (?:long|far)|how many (?:miles|minutes|kilometers|km|hours)|how much time|distance|far away|is it far)\b|^(?:is|are)\s+.+\s+far\b")
_ETA = re.compile("(?:%s)|(?:%s)" % (_STRONG.pattern.replace("(?i)", ""), _WEAK.pattern.replace("(?i)", "")), re.I)
_DISTANCE = re.compile(r"(?i)\bhow far\b|\bhow many miles\b|\bmiles away\b|\bdistance (?:to|from)\b|^(?:is|are)\s+.+\s+far\b|\bis it far\b")      # a distance question almost always means a place
_FAR = re.compile(r"(?i)\bhow far\b|\bdistance\b|\bhow many miles\b|\bmiles away\b|^(?:is|are)\s+.+\s+far\b|\bis it far\b")
_FAR_DEST = re.compile(r"(?i)\b(?:how (?:far|many (?:miles|minutes|kilometers|km|hours))(?: away)?|distance)\s+(?:is|are|to)\s+(?:it\s+(?:to\s+)?)?(.+?)\s*[?.!]*$")
_IS_FAR = re.compile(r"(?i)^(?:is|are)\s+(?!it\b)(.+?)\s+far\b")
_LEAVE = re.compile(r"(?i)\b(when (?:should|do|must|shall|will) (?:i|we)(?: (?:need|have|got))?(?: to)? (?:leave|go|head out|get going|set off)|what time (?:should|do|must) (?:i|we)(?: (?:need|have|got) to)? (?:leave|go|head out)|time to leave|leave by)\b")
_SEND = re.compile(r"(?i)\b(send|push|put|text|share|get|forward|message)\b.*\b(phone|mobile)\b|\b(navigate|directions?)\b.*\b(phone|mobile)\b|\bsend (?:it|that|the directions) to my phone\b"
                   r"|\b(?:text|message|send|email)\s+me\b.*\b(?:route|directions?|map|that|it|this)\b")
_DEST = re.compile(r"(?i)\b(?:to|for|toward|towards)\s+(.+?)\s*[?.!]*$")
_TRAIL = re.compile(r"(?i)\s+(?:from (?:here|home|my house|my place|where i am)|right now|please|today|tonight|now)$")
_LEAD = re.compile(r"(?i)^(?:(?:get|go|drive|walk|head|getting|going|driving)(?:\s+to)?|to|the)\s+")
_PRON = re.compile(r"(?i)\b(it|there|that|my next (?:appointment|meeting|event)|the appointment|the meeting|my appointment)\b")


def _sentences(text: str) -> list:
    return [x.strip() for x in re.split(r"(?<=[?.!])\s+", (text or "").strip()) if x.strip()]


def parse(text: str) -> tuple:
    """-> (intent, destination_or_''). intent is 'send' | 'leave' | 'eta' | ''. A pronoun / 'next appointment' destination is returned as ''
    (the caller's NavContext supplies it). Only the sentence that carries the request is read, so words spoken after it ("... Dakota beer garden? Hey, did you get
    that?") never become part of the destination; the last such sentence wins (a correction after the first attempt)."""
    for sent in reversed(_sentences(text) or [text or ""]):
        r = _parse_one(sent)
        if r[0]:
            return r
    return "", ""


def _parse_one(text: str) -> tuple:
    t = (text or "").strip()
    intent = "send" if _SEND.search(t) else "leave" if _LEAVE.search(t) else "eta" if _ETA.search(t) else ""
    if not intent:
        return "", ""
    dest = ""
    for rx in (_IS_FAR, _FAR_DEST, _DEST):                                   # "is X far", "how far away is X" / "how many minutes away is X", then "... to X"
        m = rx.search(t)
        if m:
            dest = m.group(1).strip(" ,")
            break
    dest = _TRAIL.sub("", dest).strip(" ,")
    while True:
        d2 = _LEAD.sub("", dest)
        if d2 == dest:
            break
        dest = d2
    if dest and (_PRON.fullmatch(dest) or _PRON.search(dest) and len(dest.split()) <= 4 or dest.lower() in ("my phone", "phone", "me", "my mobile")):
        dest = ""
    if intent == "send" and re.search(r"(?i)\bphone\b", dest):
        dest = ""
    if intent == "leave" and dest.lower() in ("leave", "go", "head out", "get going", "set off", "leave now"):         # "time to leave": 'to leave' is not a place
        dest = ""
    return intent, dest


def bias_region(query: str, region: str) -> str:
    """A bare place name is ambiguous to Google ("Skyzone Springfield" resolved to Springfield, Missouri: 1,040 miles; "Sky Zone Springfield" to New Jersey).
    Append the household's own region unless the destination already looks specific: it has a comma, a digit (street number, zip) or a trailing state code."""
    q = (query or "").strip()
    if not region or not q or "," in q or re.search(r"\d", q) or re.search(r"\b[A-Z]{2}$", q) or q.lower().endswith(region.lower()):
        return q
    return "%s, %s" % (q, region)


def _norm(x: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", re.sub(r"(?i)^(?:the|a)\s+", "", (x or "").lower()))).strip()


def resolve_place(dest: str, places: dict, threshold: float = 0.80) -> tuple:
    """Speech recognition mangles unusual names ('Takoda' came out as 'Dakota', 'Tuck-Coda', 'takota'). Match what was heard against the household's known places by
    similarity, ignoring spaces and punctuation, and use the canonical spelling. -> (label, query). A destination that is not close to any known place is
    passed through unchanged; nothing here guesses a place the household did not list."""
    d = _norm(dest)
    best, score = None, 0.0
    for name in (places or {}):
        n = _norm(name)
        r = max(difflib.SequenceMatcher(None, d, n).ratio(), difflib.SequenceMatcher(None, d.replace(" ", ""), n.replace(" ", "")).ratio())
        if r > score:
            best, score = name, r
    if best is not None and score >= threshold:
        return best, (places.get(best) or best)
    return dest, dest


def parse_duration_s(v) -> int | None:
    """Routes durations are strings like '1234s'."""
    if isinstance(v, (int, float)):
        return int(v)
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)s\s*", str(v or ""))
    return int(float(m.group(1))) if m else None


def spoken_minutes(seconds: int) -> str:
    m = max(1, round(seconds / 60))
    if m < 60:
        return "%d minute%s" % (m, "" if m == 1 else "s")
    h, r = divmod(m, 60)
    return "%d hour%s%s" % (h, "" if h == 1 else "s", (" %d minute%s" % (r, "" if r == 1 else "s")) if r else "")


def clock(t: dt.datetime) -> str:
    return t.strftime("%-I:%M %p").lstrip("0")


def nav_uri(destination: str) -> str:
    """Web link: Google Maps directions in any browser (the desktop path; on Android it also opens the Maps app via App Links)."""
    return "https://www.google.com/maps/dir/?api=1&travelmode=driving&destination=" + urllib.parse.quote(destination, safe="")


def nav_app_uri(destination: str) -> str:
    """Android path: tapping the notification starts turn-by-turn in the Google Maps app. The Companion app does not open bare custom schemes
    (google.navigation: errored on tap, verified on a real phone), but it does open Android intent: URIs, which carry the scheme and the Maps package."""
    return "intent:q=" + urllib.parse.quote(destination, safe="") + "#Intent;scheme=google.navigation;package=com.google.android.apps.maps;end"


def build_request(home: tuple, destination, depart: dt.datetime | None) -> dict:
    """`destination` is an address/name string, or a (lat, lng) pair (a place Google Places already pinned down)."""
    dest = ({"location": {"latLng": {"latitude": destination[0], "longitude": destination[1]}}} if isinstance(destination, (tuple, list)) else {"address": destination})
    body = {"origin": {"location": {"latLng": {"latitude": home[0], "longitude": home[1]}}},
            "destination": dest,
            "travelMode": "DRIVE", "routingPreference": "TRAFFIC_AWARE", "units": "IMPERIAL"}
    if depart is not None:
        body["departureTime"] = depart.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return body


# ----------------------------------------------------------------------------------------------- Routes API
async def route(cfg: NavConfig, destination: str, depart: dt.datetime | None = None, detail: bool = False):
    """-> ('ok', seconds, static_seconds, meters, parsed) | ('none',) | ('auth',) | ('rate',) | ('error', code) | ('down',).
    `detail` asks for polylines, steps and alternates too; `parsed` is route_store.parse_routes() of the answer (None when not asked)."""
    headers = {"X-Goog-Api-Key": cfg.api_key, "X-Goog-FieldMask": rs.DETAIL_FIELD_MASK if detail else FIELD_MASK, "Content-Type": "application/json"}
    body = build_request(cfg.home, destination, depart)
    try:
        status, data = await cfg.post_json(ROUTES_URL, headers, rs.detail_request(body) if detail else body)
    except Exception as e:                                                      # noqa: BLE001 - network failures are one honest outcome
        return ("down", type(e).__name__)
    if status in (401, 403):
        return ("auth",)
    if status == 429:
        return ("rate",)
    if status == 404:
        return ("none",)
    if status == 400:                                                           # unresolvable address / bad time: nothing usable came back
        return ("none",)
    if status >= 400:
        return ("error", status)
    routes = (data or {}).get("routes") or []
    if not routes:
        return ("none",)
    r = routes[0]
    secs = parse_duration_s(r.get("duration"))
    if secs is None:
        return ("error", "malformed")
    return ("ok", secs, parse_duration_s(r.get("staticDuration")) or secs, int(r.get("distanceMeters") or 0), rs.parse_routes(data) if detail else None)


def _fail(code: str, speech: str, status: Status = Status.EXECUTION_FAILED, **tel) -> ToolResult:
    return ToolResult(status, speech, reason=code, telemetry={"code": code, **tel}, domain="navigation")


def _from_route(res) -> ToolResult | None:
    kind = res[0]
    if kind == "ok":
        return None
    if kind == "none":
        return ToolResult(Status.NO_MATCH, "I couldn't find a driving route there.", reason="no_route", telemetry={"code": "no_route"}, domain="navigation")
    if kind == "auth":
        return _fail("routes_auth_failed", "Google rejected the navigation key, so I can't look up routes right now.")
    if kind == "rate":
        return _fail("routes_rate_limited", "Google says I'm asking too often. Try again in a minute.")
    if kind == "down":
        return _fail("routes_unreachable", "I couldn't reach Google Maps just now.")
    return _fail("routes_error", "Google Maps returned an error, so I can't give you a route.")


def traffic_note(secs: int, static: int) -> str:
    extra = secs - static
    return (", about %s more than usual because of traffic" % spoken_minutes(extra)) if extra >= 300 else ""


# ----------------------------------------------------------------------------------------------- places (Google Places API (New) text search, biased to home)
@dataclass
class Place:
    name: str
    address: str
    lat: float
    lng: float


@dataclass
class Dest:
    label: str                      # what the household calls it / the place name Google found
    route_to: object                # address string, or (lat, lng)
    spoken: str = ""                # "Costco Wholesale on Boston Boulevard" when Google Places named it; "" otherwise
    source: str = "address"         # places | address | fallback


_ABBR = {"blvd": "Boulevard", "st": "Street", "rd": "Road", "ave": "Avenue", "hwy": "Highway", "dr": "Drive", "ln": "Lane", "pkwy": "Parkway", "ct": "Court", "pl": "Place",
         "cir": "Circle", "ter": "Terrace", "n": "North", "s": "South", "e": "East", "w": "West", "ne": "Northeast", "nw": "Northwest", "se": "Southeast", "sw": "Southwest", "fwy": "Freeway"}
_PLACES_CACHE: dict = {}
PLACES_TTL_S = 24 * 3600


def spoken_street(address: str) -> str:
    """'7373 Boston Blvd, Springfield, VA 22150, USA' -> 'Boston Boulevard' (the street, without the number, abbreviations spoken out)."""
    first = (address or "").split(",")[0].strip()
    first = re.sub(r"^\d+[A-Za-z]?\s+", "", first)
    return " ".join(_ABBR.get(w.lower().rstrip("."), w) for w in first.split())


async def find_places(cfg: NavConfig, query: str):
    """Google Places text search near home -> [Place] (nearest-ish first), [] when Google found nothing, None when the lookup itself failed (denied, rate limit, down),
    so the caller can fall back to handing Routes the bare name. Results are cached for a day: the same question costs nothing the second time."""
    key = ((query or "").lower().strip(), round(cfg.home[0], 2), round(cfg.home[1], 2))
    hit = _PLACES_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < PLACES_TTL_S:
        return hit[1]
    headers = {"X-Goog-Api-Key": cfg.api_key, "X-Goog-FieldMask": PLACES_MASK, "Content-Type": "application/json"}
    body = {"textQuery": query, "maxResultCount": 3, "locationBias": {"circle": {"center": {"latitude": cfg.home[0], "longitude": cfg.home[1]}, "radius": PLACES_RADIUS_M}}}
    try:
        status, data = await cfg.post_json(PLACES_URL, headers, body)
    except Exception:                                                           # noqa: BLE001
        return None
    if status >= 400:
        return None
    out = []
    for p in (data or {}).get("places") or []:
        loc = p.get("location") or {}
        try:
            out.append(Place(((p.get("displayName") or {}).get("text") or "").strip(), p.get("formattedAddress") or "", float(loc["latitude"]), float(loc["longitude"])))
        except (KeyError, TypeError, ValueError):
            continue
    out = [o for o in out if o.name]
    _PLACES_CACHE[key] = (time.monotonic(), out)
    return out


async def resolve_destination(cfg: NavConfig, raw: str, label: str = "", listed: bool = False) -> Dest:
    """What to route to. A street address goes to Routes as written. A named place ("Costco", "Skyzone Springfield") is looked up with Google Places near home and
    routed to by coordinates, so it is the one near you and not a same-named town or store elsewhere ("Skyzone Springfield" was Springfield, Missouri). If Places is not
    available or finds nothing, the bare name (with the household region appended) goes to Routes as before."""
    raw = (raw or "").strip()
    if cfg.use_places and raw and not re.search(r"\b\d+\s+\w+", raw):
        found = await find_places(cfg, raw)
        if found:
            p = found[0]
            street = spoken_street(p.address)
            return Dest(p.name, (p.lat, p.lng), ("%s on %s" % (p.name, street)) if street else p.name, "places")
        return Dest(label or raw, raw if listed else bias_region(raw, cfg.region), "", "fallback")
    return Dest(label or raw, bias_region(raw, cfg.region) if (raw and not listed and not re.search(r"\d", raw)) else raw, "", "address")


# ----------------------------------------------------------------------------------------------- leave-by: which calendar event?
_STOP = frozenset("a an the my our your their his her for to at on in of when what time should do does did i we you need have has got leave leaving head out go get going set off by is "
                  "it that this next appointment meeting event schedule please then so be there arrive arriving".split())
HORIZON_H = 36


def _words(x: str) -> set:
    return {w for w in re.findall(r"[a-z0-9]+", (x or "").lower()) if len(w) > 2 and w not in _STOP}


def pick_event(text: str, events: list, now: dt.datetime, horizon_h: float = HORIZON_H):
    """Which upcoming event does 'when should I leave (for X)' mean? -> (event | None, spoken_reason, kind), kind in ok | no_events | no_match | no_location.
    Timed events from 15 minutes ago to `horizon_h` ahead. Words in the request that match an event title pick that event; otherwise the first upcoming event that
    HAS a location (a video call has nowhere to drive to). Pure: `events` are calendar_ops.Event-like (summary, start, all_day, location)."""
    up = sorted((e for e in events if not e.all_day and now - dt.timedelta(minutes=15) <= e.start <= now + dt.timedelta(hours=horizon_h)), key=lambda e: e.start)
    if not up:
        return None, "I don't see anything on your calendar in the next day and a half.", "no_events"
    want = _words(text)
    pool = [e for e in up if want & _words(e.summary)] if want else up
    if want and not pool:
        return None, "I don't see an event like that on your calendar in the next day and a half.", "no_match"
    for e in pool:
        if (e.location or "").strip():
            return e, "", "ok"
    e = pool[0]
    return None, "Your next event, %s at %s, doesn't have a location, so I can't work out the drive." % (e.summary, clock(e.start)), "no_location"


_EVENT_TITLE = re.compile(r"\b(?:birthday|appointment|meeting|calendar event|party|recital|rehearsal|practice|ceremony|wedding)\b", re.I)
_EVENT_DAY = re.compile(
    r"\s+(?:(?:on|this|next)\s+)?(?:today|tonight|tomorrow|yesterday|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|weekend|week)$",
    re.I,
)
_EVENT_TIME = re.compile(r"\s+at (1[0-2]|0?[1-9])(?::([0-5][0-9]))?\s*([ap])m\b", re.I)
_ORDINALS = (
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth "
    "thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth"
).split()


def calendar_eta(text: str) -> bool:
    """An explicit request to travel to something that sounds like an event."""
    intent, destination = parse(text)
    return intent == "eta" and bool(_EVENT_TITLE.search(destination) and (_STRONG.search(text) or _DISTANCE.search(text)))


def match_eta_events(destination: str, events: list) -> list:
    """Match a title, with optional day and time qualifiers, without using its venue as a guess."""
    time_match = _EVENT_TIME.search(destination)
    title = _EVENT_DAY.sub("", _EVENT_TIME.sub("", destination))

    def title_key(value):
        value = re.sub(r"[’']s\b", "", value.lower())
        value = re.sub(r"\bbirthday party\b", "birthday", value)
        value = re.sub(r"\b(\d+)(?:st|nd|rd|th)\b", r"\1", value)
        return " ".join(str(_ORDINALS.index(w) + 1) if w in _ORDINALS else w for w in _norm(value).split())

    wanted = title_key(title)
    if not wanted:
        return []
    candidates = []
    for event in events:
        if time_match:
            hour = int(time_match[1]) % 12 + (12 if time_match[3].lower() == "p" else 0)
            if event.all_day or (event.start.hour, event.start.minute) != (hour, int(time_match[2] or 0)):
                continue
        candidates.append((title_key(event.summary), event))
    exact = [event for key, event in candidates if key == wanted]
    if exact:
        return exact
    # Repeated letters are a common name transcription difference (e.g. Hanna/Hana).
    # Require every other character to agree, and keep all ties for clarification.
    simple = re.sub(r"([a-z])\1+", r"\1", wanted)
    return [event for key, event in candidates if re.sub(r"([a-z])\1+", r"\1", key) == simple]


# ----------------------------------------------------------------------------------------------- the request
async def handle(text: str, ctx: NavContext | None, cfg: NavConfig, now: dt.datetime | None = None) -> ToolResult:
    now = now or dt.datetime.now().astimezone()
    intent, dest = parse(text)
    if not intent:
        return ToolResult(Status.UNSUPPORTED, None, reason="not_navigation", domain="navigation")
    if not cfg.api_key or not cfg.post_json or not cfg.home:
        return _fail("not_configured", "Navigation isn't set up yet: it needs a Google Maps key.", Status.UNAVAILABLE)
    active = cfg.store.get() if cfg.store else None
    event_eta = intent == "eta" and ctx and ctx.title and ctx.destination
    if event_eta or (intent == "leave" and ctx and ctx.event_start and ctx.destination):
        dest = ""  # The matched event's location is the route destination.
    label, query = resolve_place(dest, cfg.places) if dest else ("", "")
    raw = query or (active.destination_label if (intent == "send" and active) else "") or (ctx.destination if ctx else "")
    if not raw:
        return ToolResult(Status.AMBIGUOUS, "Where to?", reason="no_destination", telemetry={"code": "no_destination"}, domain="navigation")
    start = ctx.event_start if (ctx and not dest and ctx.event_start) else None
    listed = bool(dest) and (label != dest or dest in (cfg.places or {}))             # a household place: used as listed, never region-biased

    if intent == "send":
        return await _send(cfg, _send_target(active, dest, raw))

    if intent == "leave":
        if not start:
            return ToolResult(Status.AMBIGUOUS, "What time do you need to be there?", reason="no_arrival_time", telemetry={"code": "no_arrival_time"}, domain="navigation")
        depart = max(now + dt.timedelta(minutes=1), start - dt.timedelta(minutes=30))
        target = await resolve_destination(cfg, raw, label, listed)
        res = await route(cfg, target.route_to, depart if depart > now + dt.timedelta(minutes=2) else None, detail=cfg.store is not None)
        bad = _from_route(res)
        if bad:
            return bad
        _, secs, static, meters, parsed = res
        leave_at = start - dt.timedelta(seconds=secs) - dt.timedelta(minutes=cfg.buffer_min)
        predicted = depart > now + dt.timedelta(minutes=2)
        title = (" for " + ctx.title) if (ctx and ctx.title) else ""
        if leave_at <= now:
            speech = "You should leave now: the drive is %s and you need to be there at %s%s." % (spoken_minutes(secs), clock(start), title)
        else:
            speech = "Leave by %s to be there at %s%s. The drive is %s%s, plus a %d minute buffer." % (
                clock(leave_at), clock(start), title, ("typically " if predicted else "") + spoken_minutes(secs), traffic_note(secs, static), cfg.buffer_min)
        tel = {"code": "leave_by", "eta_s": secs, "buffer_min": cfg.buffer_min, "predicted": predicted}
        if cfg.store is not None and parsed and parsed[0]:
            kept = cfg.store.set((ctx.title if ctx and ctx.title else "") or target.label or raw, parsed[0], parsed[1], parsed[2])     # "show it" / "send it to my phone" now mean this trip
            tel.update(routes=len(parsed[0]), route_id=kept.id)
            if cfg.offer_display:
                speech += OFFER
                tel["offer"] = True
        return ToolResult(Status.SUCCESS, speech, reason="read", telemetry=tel, domain="navigation")

    target = await resolve_destination(cfg, raw, label, listed)
    res = await route(cfg, target.route_to, None, detail=cfg.store is not None)     # eta (+ polyline, steps, alternates when there is a store to keep them in)
    bad = _from_route(res)
    if bad:
        return bad
    _, secs, static, meters, parsed = res
    miles = meters / 1609.344
    dist = ("%.0f" % miles if miles >= 10 else "%.1f" % miles).replace(".0", "")
    plural = "" if dist == "1" else "s"
    if event_eta:
        speech = "It's about %s by car to %s, around %s mile%s with current traffic%s." % (
            spoken_minutes(secs), ctx.title, dist, plural, traffic_note(secs, static))
    elif _FAR.search(text or ""):                                           # "how far is it to X": the distance first, then the drive
        if target.spoken:                                                 # name the place Google picked, so a wrong guess is caught by ear
            speech = "%s is about %s mile%s away, around %s by car with current traffic%s." % (target.spoken, dist, plural, spoken_minutes(secs), traffic_note(secs, static))
        else:
            speech = "It's about %s mile%s, around %s by car with current traffic%s." % (dist, plural, spoken_minutes(secs), traffic_note(secs, static))
    elif target.spoken:
        speech = "It's about %s by car with current traffic%s to %s, %.0f mile%s." % (spoken_minutes(secs), traffic_note(secs, static), target.spoken, miles, "" if round(miles) == 1 else "s")
    else:
        speech = "It's about %s by car with current traffic%s, %.0f mile%s." % (spoken_minutes(secs), traffic_note(secs, static), miles, "" if round(miles) == 1 else "s")
    tel = {"code": "eta", "eta_s": secs, "static_s": static, "meters": meters, "resolved": target.source}
    if cfg.store is not None and parsed and parsed[0]:
        kept = cfg.store.set(ctx.title if event_eta else (target.label or raw), parsed[0], parsed[1], parsed[2])         # the route the user was just told about becomes the active route
        tel.update(routes=len(parsed[0]), route_id=kept.id)
        if cfg.offer_display:
            speech += OFFER
            tel["offer"] = True
    return ToolResult(Status.SUCCESS, speech, reason="read", telemetry=tel, domain="navigation")


def _send_target(active, dest: str, raw: str) -> str:
    """What the phone link points at: the active route's exact coordinates when the user means 'it' (no destination spoken), else the text."""
    if not dest and active and active.destination:
        return "%.6f,%.6f" % tuple(active.destination)
    return raw


async def _send(cfg: NavConfig, destination: str) -> ToolResult:
    """Hand the destination to the phone (a tap opens directions). No read-back exists, so the best outcome is UNVERIFIED and it is never auto-retried."""
    if not cfg.notify:
        return _fail("no_phone_target", "I don't have a phone to send that to yet.", Status.UNAVAILABLE)
    try:
        ok = await cfg.notify("Navigate", "Tap to start directions in Google Maps", nav_app_uri(destination), nav_uri(destination))
    except Exception as e:                                                  # noqa: BLE001
        return _fail("notify_unverified", "I tried to send it to your phone but couldn't tell whether it arrived.", Status.UNVERIFIED, err=type(e).__name__)
    if not ok:
        return _fail("notify_failed", "I couldn't send the directions to your phone.")
    return ToolResult(Status.UNVERIFIED, "I sent the directions to your phone. Tap the notification to start.", reason="notify_sent_no_readback",
                      telemetry={"code": "notify_sent"}, domain="navigation", side_effect=True)


async def send_active(cfg: NavConfig) -> ToolResult:
    """The kiosk viewer's Send-to-phone button: the active route's destination to the phone. Never recalculates."""
    a = cfg.store.get() if cfg.store else None
    if not a:
        return ToolResult(Status.NO_MATCH, "I don't have a route to send.", reason="no_active_route", telemetry={"code": "no_active_route"}, domain="navigation")
    return await _send(cfg, _send_target(a, "", a.destination_label))


# ----------------------------------------------------------------------------------------------- should this module answer?
_NOT_PLACE = re.compile(r"(?i)\b(sun|moon|mars|venus|jupiter|saturn|mercury|neptune|pluto|earth|space|planet|christmas|thanksgiving|easter|halloween|new year|birthday|weekend|summer|winter|spring|"
                        r"tomorrow|tonight|midnight|noon|bedtime|infinity|forever|miles?|kilometers?|meters?|feet|inch(?:es)?|boil|egg|eggs|pancakes?)\b")
_VERBISH = re.compile(r"(?i)^(?:boil|learn|cook|bake|make|fix|finish|become|lose|build|write|read|do|find|get|be|see|know|understand|solve|fill|charge|heat|clean|wash|making|cooking|baking|doing|learning)\b")
_PLACE_NOUN = re.compile(r"(?i)\b(cafe|coffee|restaurant|pizza|pizzeria|bar|pub|garden|park|mall|store|shop|market|supermarket|grocery|school|college|university|station|airport|hospital|clinic|"
                         r"pharmacy|bank|library|museum|theat(?:er|re)|cinema|church|gym|hotel|motel|inn|office|center|centre|plaza|stadium|arena|beach|lake|trail|diner|bakery|dentist|"
                         r"doctor|vet|daycare|home|house|work|downtown|town|city|street|st|road|rd|avenue|ave|drive|dr|lane|ln|boulevard|blvd|highway|court|place|trampoline|"
                         r"brewery|winery|farm|camp|resort|marina|pool|rink|arcade|theme park)\b")


def place_ok(dest: str, strong: bool, places: dict = None) -> bool:
    """Does this destination look like somewhere you could drive? A strong navigational cue ("directions to", "take me to") accepts almost anything except the obvious
    non-places (the sun, Christmas, "boil an egg"); a weak cue ("how long to", "how far is", "how many miles") also needs a place signal: a digit (street number), a capitalised
    name, a place noun (cafe, airport, mall, park ...) or one of the household's known places. This is the rule version of what a small model could judge better (NLR-3)."""
    d = (dest or "").strip()
    if not d or _NOT_PLACE.search(d) or _VERBISH.match(d):
        return False
    if strong:
        return True
    if places and (resolve_place(d, places)[0] != d or d in places):
        return True
    return bool(re.search(r"\d", d) or re.search(r"\b[A-Z][a-z]", d) or _PLACE_NOUN.search(d))


def owns(text: str, store=None, places: dict = None) -> bool:
    """True when this module should answer `text` (callers route on it). An ETA/distance question needs a destination that looks like a place (`place_ok`); 'send it to my
    phone' is ours only with an active route (or a destination); a pronoun-only 'when should I leave' needs calendar context the caller may supply, so it is claimed only by
    the caller that has it."""
    intent, dest = parse(text)
    if intent == "eta":
        return calendar_eta(text) or place_ok(dest, bool(_STRONG.search(text or "") or _DISTANCE.search(text or "")), places)
    if intent == "send":
        return bool(dest) or bool(store and store.get())
    if intent == "leave":                                                       # the caller (tools.nav_request) looks up the calendar event; with none it says so
        return True
    return False
