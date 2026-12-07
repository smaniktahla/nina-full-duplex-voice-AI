"""Media request status for the voice assistant: "what's the status of our requests", "is <title> in Plex yet", "is anything stalled".

Read-only. Three services answer, all reached through an injected `fetch(service, path, params) -> json | None` (None = unreachable; the caller
owns the HTTP and the credentials):

  * seerr   : the requests, their approval state and whether each title is AVAILABLE. Seerr marks a title available when its Plex scan
              finds it (new items every few minutes, full rescan nightly), so "available in Plex" can lag a freshly imported file.
  * radarr / sonarr : the download queues. They are the only place a stalled download, a failed one or one waiting to import shows up.

Same contract as home_ops / random_ops (result.ToolResult):
  * a request this module does not recognise is UNSUPPORTED with no speech (the caller carries on);
  * if Seerr cannot be reached the result is UNAVAILABLE *with speech*, so nobody improvises a status; if only a queue is down the answer
    says the download state is unknown instead of guessing;
  * several equally plausible titles are AMBIGUOUS and the answer asks which;
  * telemetry carries counts and the intent kind only, never titles (what a household watches is private).

Pure, stdlib only.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Any, Awaitable, Callable, Optional

from .result import Status, ToolResult

DOMAIN = "media"
Fetch = Callable[[str, str, dict], Awaitable[Any]]

# Seerr media status
PENDING, PROCESSING, PARTIAL, AVAILABLE = 2, 3, 4, 5
# Seerr request status
REQ_PENDING, REQ_APPROVED, REQ_DECLINED = 1, 2, 3

_BAD_STATES = {"importblocked", "failedpending", "failed", "ignored"}


@dataclass
class MediaConfig:
    recent: int = 40               # how many of the most recently touched requests an overview looks at
    max_titles: int = 6            # title look-ups per answer (each is one Seerr call)
    say_max: int = 3               # titles named in one spoken sentence
    new_days: int = 7              # "anything new in Plex" looks this far back
    now: Optional[Callable[[], Any]] = None   # injectable clock for tests


@dataclass
class Intent:
    kind: str                      # overview | problems | downloading | new | title
    title: Optional[str] = None


# ----------------------------------------------------------------------------------------------- parsing (pure)
_ANCHOR = re.compile(r"(?i)\b(plex|seerr|overseerr|requests?|requested|downloads?|downloaded|downloading|stalled|stuck|torrents?|queue|queued)\b")
_PROBLEM = re.compile(r"(?i)\b(stalled|stuck|failed|problems?|issues?|errors?|not (?:downloading|working|moving)|broken)\b")
_DOWNLOADING = re.compile(r"(?i)\b(?:what(?:'s| is| are)|which|anything|everything)\b.*\bdownloading\b|\bdownload (?:status|progress|queue)\b|\bin the (?:download )?queue\b")
_NEW = re.compile(r"(?i)\b(?:anything|what(?:'s| is)?|any) new\b.*\b(?:plex|available|ready|arrived)\b|\bnew (?:movies|shows|stuff)\b.*\b(?:plex|available|ready)\b|\brecently added\b|\bjust (?:came in|arrived|finished|got added)\b|\badded to plex\b")
_OVERVIEW = re.compile(
    r"(?i)\b(?:status|state|how(?:'s| are| is)?)\b.*\b(?:requests?|requested)\b"
    r"|\bwhat (?:have|did|has) (?:we|i|anyone|somebody)\b.*\brequest"
    r"|\b(?:our|my|the) (?:movie |show |media |tv )?requests?\b")
_FRAME = re.compile(
    r"(?i)^(?:hey nina,?\s*)?(?:please\s*)?(?:can you (?:tell me|check)\s*)?"
    r"(?:(?:what(?:'s| is) the (?:status|state) of|what happened (?:to|with)|where(?:'s| is)|has|have|did|does|is|are|was)\s+)")
_TAIL = re.compile(
    r"(?i)\s+(?:(?:finished|done|ready|available|downloaded|downloading|stalled|stuck|come in|showed? up|show up|got|made it|"
    r"in plex|on plex|in seerr|yet|already|request(?:ed)?|been|go through|went through|come through)\b.*)$")
_LEAD = {"movie", "show", "series", "film", "tv", "our", "my", "that", "this"}          # only stripped from the FRONT: "Sample Show" keeps "Show"
_ARTICLE = {"the", "a", "an"}                                                              # dropped only in "the show X", never from "The Example"
_GENERIC = {"anything", "everything", "something", "any", "all", "nothing", "else", "one", "ones", "things", "stuff", "there", "what", "what's", "whats", "which", "how", "how's", "hows",
            "right", "now", "still", "currently", "lately", "recently", "new", "download", "downloads", "downloading", "plex", "request", "requests", "requested", "queue",
            "torrent", "torrents", "we", "i", "it", "are", "is", "the", "our", "my", "have", "has", "did", "does", "do", "was", "were", "status", "state", "problem", "problems", "issue", "issues", "stalled", "stuck"}


def _norm(s) -> str:
    return re.sub(r"^(?:the|a|an)\s+", "", re.sub(r"[^a-z0-9 ]", "", (s or "").lower())).strip()


def extract_title(text: str) -> Optional[str]:
    t = " ".join(re.sub(r"[?!.,]", " ", (text or "")).split())
    t = _FRAME.sub("", t)
    t = _TAIL.sub("", t)
    words = t.split()
    while words and (words[0].lower() in _LEAD or (words[0].lower() in _ARTICLE and len(words) > 1 and words[1].lower() in _LEAD)):
        words.pop(0)
    if not words or all(w.lower() in _GENERIC for w in words) or len(words) > 8:
        return None
    return " ".join(words)


def parse(text: str) -> Optional[Intent]:
    """Spoken request -> Intent, or None. Requires a media anchor word (plex, request, download...) so ordinary talk is never claimed."""
    t = " ".join((text or "").split())
    if not t or len(t.split()) > 30 or not _ANCHOR.search(t):
        return None
    title = extract_title(t)
    if _NEW.search(t):
        return Intent("new")
    if title and re.search(r"(?i)\b(plex|available|ready|downloaded|downloading|finished|stalled|stuck|yet|status of|happened|requested?|(?:go|goes|went|come|came) through|approved)\b", t) and not _OVERVIEW.search(t):
        return Intent("title", title)
    if _PROBLEM.search(t):
        return Intent("problems")
    if _DOWNLOADING.search(t):
        return Intent("downloading")
    if _OVERVIEW.search(t):
        return Intent("overview")
    return None


def owns(text: str) -> bool:
    return parse(text) is not None


# ----------------------------------------------------------------------------------------------- classification (pure)
def _stalled(rec: dict) -> bool:
    blob = " ".join([str(rec.get("errorMessage") or "")] + [m for s in rec.get("statusMessages") or [] for m in s.get("messages", [])]).lower()
    return "stalled" in blob


def queue_state(rec: dict) -> str:
    """One queue record -> stalled | problem | import_pending | downloading | queued | paused."""
    if _stalled(rec):
        return "stalled"
    state = str(rec.get("trackedDownloadState") or "").lower()
    if rec.get("errorMessage") or str(rec.get("trackedDownloadStatus") or "").lower() == "error" or state in _BAD_STATES:
        return "problem"
    if state == "importpending" or str(rec.get("status") or "") == "completed":
        return "import_pending"
    if str(rec.get("status") or "") == "paused":
        return "paused"
    return "queued" if str(rec.get("status") or "") == "queued" else "downloading"


def _pct(rec: dict) -> Optional[int]:
    size, left = rec.get("size") or 0, rec.get("sizeleft")
    return None if not size or left is None else max(0, min(100, round(100 * (size - left) / size)))


def request_state(req: dict, records: list) -> tuple:
    """(state, detail) for one Seerr request given the queue records that belong to it.
    states: declined | waiting_approval | available | partial | stalled | problem | import_pending | downloading | not_found | pending"""
    if req.get("status") == REQ_DECLINED:
        return "declined", None
    if req.get("status") == REQ_PENDING:
        return "waiting_approval", None
    ms = (req.get("media") or {}).get("status")
    if ms == AVAILABLE:
        return "available", None
    kinds = [queue_state(r) for r in records]
    for k in ("stalled", "problem"):
        if k in kinds:
            return k, None
    if "import_pending" in kinds:
        return "import_pending", None
    if any(k in kinds for k in ("downloading", "queued", "paused")):
        pcts = [p for p in (_pct(r) for r in records) if p is not None]
        return "downloading", (round(sum(pcts) / len(pcts)) if pcts else None)
    if ms == PARTIAL:
        return "partial", None
    if ms in (PROCESSING, PENDING):
        return "not_found", None                      # approved and wanted, but no release is in any queue
    return "pending", None


def match_records(req: dict, radarr: list, sonarr: list) -> list:
    m = req.get("media") or {}
    tmdb, tvdb = m.get("tmdbId"), m.get("tvdbId")
    if req.get("type") == "movie":
        return [r for r in radarr if (r.get("movie") or {}).get("tmdbId") == tmdb]
    return [r for r in sonarr if (r.get("series") or {}).get("tmdbId") == tmdb or (tvdb and (r.get("series") or {}).get("tvdbId") == tvdb)]


# ----------------------------------------------------------------------------------------------- speech (pure)
def _join(names: list, more: int = 0) -> str:
    names = list(names)
    if more:
        names.append("%d more" % more)
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _count(n: int, singular: str, plural: str) -> str:
    return "%d %s" % (n, singular if n == 1 else plural)


def say_overview(groups: dict, names: dict, total: int, cfg: MediaConfig, queues_ok: bool = True) -> str:
    """groups: state -> [request id]; names: request id -> title."""
    if total == 0:
        return "There are no requests in Seerr."
    parts = []
    for key, label in (("available", "available in Plex"), ("downloading", "downloading"), ("import_pending", "downloaded and waiting to be imported"),
                       ("stalled", "stalled"), ("problem", "having a problem"), ("not_found", "approved but not downloading yet"),
                       ("waiting_approval", "waiting for approval"), ("partial", "partly available"), ("declined", "declined")):
        n = len(groups.get(key) or [])
        if n:
            parts.append("%d %s %s" % (n, "is" if n == 1 else "are", label))
    out = "Of the %d most recent requests, %s." % (total, _join(parts))
    for key, lead in (("stalled", "Stalled"), ("problem", "Problems"), ("waiting_approval", "Waiting for approval")):
        ids = groups.get(key) or []
        if ids:
            shown = [names[i] for i in ids[:cfg.say_max] if i in names]
            if shown:
                out += " %s: %s." % (lead, _join(shown, max(0, len(ids) - len(shown))))
    if not queues_ok:
        out += " I could not reach the download apps, so download progress may be incomplete."
    return out


def say_title(title: str, state: str, detail, kind: str = "title") -> str:
    if state == "available":
        return "%s is available in Plex." % title
    if state == "partial":
        return "%s is only partly available in Plex so far." % title
    if state == "downloading":
        return "%s is downloading%s." % (title, ", about %d percent done" % detail if detail is not None else "")
    if state == "import_pending":
        return "%s finished downloading and is waiting to be imported." % title
    if state == "stalled":
        return "%s is stalled: the download has no connections right now." % title
    if state == "problem":
        return "%s has a download problem. It will need a look in the download apps." % title
    if state == "not_found":
        return "%s was approved, but nothing is downloading yet. No release has been found." % title
    if state == "waiting_approval":
        return "%s is waiting for approval." % title
    if state == "declined":
        return "The request for %s was declined." % title
    return "%s was requested, but I don't have a status for it yet." % title


# ----------------------------------------------------------------------------------------------- handle (I/O injected)
def _results(j) -> list:
    """Seerr lists come back as {"results": [...]}, Radarr/Sonarr queues as {"records": [...]}."""
    return (j.get("results") or j.get("records") or []) if isinstance(j, dict) else []


async def _titles(io: Fetch, reqs: list, cap: int, cache: dict) -> dict:
    """request id -> title, from Seerr's movie/tv detail (cached per call; one request each, at most `cap`)."""
    todo = [r for r in reqs if r["id"] not in cache][:cap]

    async def one(r):
        m = r.get("media") or {}
        j = await io("seerr", "/api/v1/%s/%s" % ("movie" if r.get("type") == "movie" else "tv", m.get("tmdbId")), {})
        if isinstance(j, dict):
            cache[r["id"]] = j.get("title") or j.get("name") or None
    await asyncio.gather(*(one(r) for r in todo))
    return cache


async def handle(text: str, io: Fetch, cfg: Optional[MediaConfig] = None) -> ToolResult:
    cfg = cfg or MediaConfig()
    it = parse(text)
    if it is None:
        return ToolResult(Status.UNSUPPORTED, None, "not_media", domain=DOMAIN)
    tel = {"kind": it.kind}
    # Seerr is the source of truth for requests; a queue being down only limits the download detail
    if it.kind == "title":
        found = await io("seerr", "/api/v1/search", {"query": it.title, "page": 1})
        if found is None:
            return ToolResult(Status.UNAVAILABLE, "I can't reach Seerr right now, so I can't check on that.", "seerr_down", tel, DOMAIN)
        # only titles Seerr knows (requested, or already found in Plex) carry a mediaInfo; search results do not list the requests themselves
        cands = [c for c in _results(found) if c.get("mediaType") in ("movie", "tv") and c.get("mediaInfo")]
        score = lambda c: SequenceMatcher(None, _norm(it.title), _norm(c.get("title") or c.get("name"))).ratio()   # noqa: E731
        cands.sort(key=score, reverse=True)
        if not cands:
            return ToolResult(Status.NO_MATCH, "I don't see %s in the requests." % it.title, "no_request", tel, DOMAIN, )
        if len(cands) > 1 and score(cands[0]) - score(cands[1]) < 0.08 and score(cands[1]) > 0.5:
            names = [c.get("title") or c.get("name") for c in cands[:2]]
            return ToolResult(Status.AMBIGUOUS, "Do you mean %s or %s?" % (names[0], names[1]), "ambiguous", tel, DOMAIN)
        c = cands[0]
        detail = await io("seerr", "/api/v1/%s/%s" % (c["mediaType"], c.get("id")), {})
        info = (detail or {}).get("mediaInfo") or c["mediaInfo"]
        if not info.get("requests") and info.get("status") not in (AVAILABLE, PARTIAL):
            return ToolResult(Status.NO_MATCH, "I don't see %s in the requests." % (c.get("title") or c.get("name") or it.title), "no_request", tel, DOMAIN)
        req = (info.get("requests") or [{"status": REQ_APPROVED}])[0]                 # in Plex without a request: still answer from its status
        req = {**req, "type": c["mediaType"], "media": {"status": info.get("status"), "tmdbId": c.get("id"), "tvdbId": info.get("tvdbId")}}
        rad, son = await asyncio.gather(io("radarr", "/api/v3/queue", {"pageSize": 200, "includeMovie": "true"}),
                                        io("sonarr", "/api/v3/queue", {"pageSize": 200, "includeSeries": "true", "includeEpisode": "true"}))
        recs = match_records(req, _results(rad), _results(son))
        state, detail = request_state(req, recs)
        tel.update(state=state, queues_ok=rad is not None and son is not None)
        speech = say_title(c.get("title") or c.get("name") or it.title, state, detail)
        if state not in ("available", "waiting_approval", "declined") and (rad is None or son is None):
            speech += " I could not reach every download app, so that may be incomplete."
        return ToolResult(Status.SUCCESS, speech, "", tel, DOMAIN)

    if it.kind == "new":
        j = await io("seerr", "/api/v1/request", {"take": 50, "sort": "modified", "filter": "available"})
        if j is None:
            return ToolResult(Status.UNAVAILABLE, "I can't reach Seerr right now, so I can't check what's new.", "seerr_down", tel, DOMAIN)
        now = (cfg.now or (lambda: datetime.now(timezone.utc)))()
        fresh = []
        for r in _results(j):
            added = _when((r.get("media") or {}).get("mediaAddedAt"))
            if added and 0 <= (now - added).total_seconds() < cfg.new_days * 86400:
                fresh.append((added, r))
        fresh.sort(key=lambda x: x[0], reverse=True)
        tel.update(total=len(fresh))
        if not fresh:
            return ToolResult(Status.SUCCESS, "Nothing new has shown up in Plex in the last %s." % ("day" if cfg.new_days == 1 else "%d days" % cfg.new_days), "", tel, DOMAIN)
        names = await _titles(io, [r for _, r in fresh[:cfg.say_max]], cfg.max_titles, {})
        shown = [names[r["id"]] for _, r in fresh[:cfg.say_max] if names.get(r["id"])]
        more = len(fresh) - len(shown)
        return ToolResult(Status.SUCCESS, "%s added to Plex in the last %s%s." % (_count(len(fresh), "title was", "titles were"), "%d days" % cfg.new_days if cfg.new_days != 1 else "day",
                                                                                   (": " + _join(shown, more)) if shown else ""), "", tel, DOMAIN)
    flt = "processing" if it.kind in ("problems", "downloading") else "all"
    take = 100 if flt == "processing" else cfg.recent
    j = await io("seerr", "/api/v1/request", {"take": take, "sort": "modified", "filter": flt})
    if j is None:
        return ToolResult(Status.UNAVAILABLE, "I can't reach Seerr right now, so I can't check on the requests.", "seerr_down", tel, DOMAIN)
    reqs = _results(j)
    pend = _results(await io("seerr", "/api/v1/request", {"take": 20, "sort": "modified", "filter": "pending"})) if it.kind == "overview" else []
    ids = {r["id"] for r in reqs}
    reqs += [r for r in pend if r["id"] not in ids]
    rad, son = await asyncio.gather(io("radarr", "/api/v3/queue", {"pageSize": 200, "includeMovie": "true"}),
                                    io("sonarr", "/api/v3/queue", {"pageSize": 200, "includeSeries": "true", "includeEpisode": "true"}))
    rr, sr = _results(rad), _results(son)
    groups: dict = {}
    for r in reqs:
        st, _ = request_state(r, match_records(r, rr, sr))
        groups.setdefault(st, []).append(r["id"])
    queues_ok = rad is not None and son is not None
    tel.update(total=len(reqs), queues_ok=queues_ok, **{k: len(v) for k, v in groups.items()})
    by_id = {r["id"]: r for r in reqs}
    if it.kind == "overview":
        need = [by_id[i] for k in ("stalled", "problem", "waiting_approval") for i in groups.get(k, [])[:cfg.say_max]]
        names = await _titles(io, need, cfg.max_titles, {})
        return ToolResult(Status.SUCCESS, say_overview(groups, names, len(reqs), cfg, queues_ok), "", tel, DOMAIN)
    wanted = ("stalled", "problem") if it.kind == "problems" else ("downloading", "stalled", "problem", "import_pending")
    hit = [by_id[i] for k in wanted for i in groups.get(k, [])]
    if not queues_ok and not hit:
        return ToolResult(Status.UNAVAILABLE, "I can't reach the download apps, so I can't tell what is downloading.", "queues_down", tel, DOMAIN)
    if not hit:
        return ToolResult(Status.SUCCESS, "Nothing is stalled or having problems." if it.kind == "problems" else "Nothing is downloading right now.", "", tel, DOMAIN)
    names = await _titles(io, hit, cfg.max_titles, {})
    lines = []
    for k in wanted:
        shown = [names[i] for i in groups.get(k, [])[:cfg.say_max] if i in names]
        if groups.get(k):
            label = {"stalled": "stalled", "problem": "having a problem", "downloading": "downloading", "import_pending": "waiting to be imported"}[k]
            n = len(groups[k])
            lines.append("%s %s%s" % (_count(n, "title is", "titles are"), label, (": " + _join(shown, max(0, n - len(shown)))) if shown else ""))
    return ToolResult(Status.SUCCESS, "; ".join(lines) + ".", "", tel, DOMAIN)


def _when(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
