"""media_ops: parser, queue/request classification, spoken answers, and the honesty contract. All fixtures are synthetic (this repo is public)."""
import asyncio

import pytest

from needle_voice import media_ops as m
from needle_voice.result import Status


def run(c): return asyncio.run(c)


# ------------------------------------------------------------------ parser
@pytest.mark.parametrize("text,kind,title", [
    ("what's the status of our requests", "overview", None),
    ("is there anything new on plex", "new", None),
    ("what was recently added to plex", "new", None),
    ("what have we requested lately", "overview", None),
    ("is anything stalled in the downloads", "problems", None),
    ("are any downloads stuck", "problems", None),
    ("what's downloading right now", "downloading", None),
    ("is Example Movie in Plex yet", "title", "Example Movie"),
    ("has the show Sample Show finished downloading", "title", "Sample Show"),
    ("what happened to Sample Show", None, None),                # no media anchor word: not ours
    ("is Example Movie stalled", "title", "Example Movie"),
    ("did the Example Movie request go through", "title", "the Example Movie"),      # an article stays: it may be part of the title ("The Example")
    ("has the show Sample Show finished downloading", "title", "Sample Show"),
    ("is The Example Trilogy in plex yet", "title", "The Example Trilogy"),
    ("what's the status of Example Movie", None, None),          # same: needs an anchor (plex/request/download)
])
def test_parser(text, kind, title):
    it = m.parse(text)
    assert (it.kind if it else None) == kind
    if title:
        assert it.title == title


@pytest.mark.parametrize("text", ["what time is it", "turn on the lights", "flip a coin", "play some music", "what's the weather", "set a timer for ten minutes",
                                  "show me the route", "what's the status of the front door"])
def test_ordinary_requests_are_not_claimed(text):
    assert m.parse(text) is None and not m.owns(text)


# ------------------------------------------------------------------ classification
def rec(**kw):
    base = {"status": "downloading", "trackedDownloadStatus": "ok", "trackedDownloadState": "downloading", "errorMessage": "", "statusMessages": [], "size": 1000, "sizeleft": 250}
    base.update(kw); return base


def test_queue_states():
    assert m.queue_state(rec()) == "downloading"
    assert m.queue_state(rec(status="queued")) == "queued"
    assert m.queue_state(rec(status="paused")) == "paused"
    assert m.queue_state(rec(status="warning", errorMessage="The download is stalled with no connections")) == "stalled"
    assert m.queue_state(rec(statusMessages=[{"title": "x", "messages": ["Download is stalled"]}])) == "stalled"
    assert m.queue_state(rec(errorMessage="qBittorrent is reporting missing files")) == "problem"
    assert m.queue_state(rec(trackedDownloadState="importBlocked")) == "problem"
    assert m.queue_state(rec(status="completed", trackedDownloadStatus="warning", trackedDownloadState="importPending")) == "import_pending"


def req(i, kind="movie", status=2, media=3, tmdb=100):
    return {"id": i, "status": status, "type": kind, "media": {"status": media, "tmdbId": tmdb + i, "tvdbId": None}}


def test_request_states():
    assert m.request_state(req(1, status=1), []) == ("waiting_approval", None)
    assert m.request_state(req(1, status=3), []) == ("declined", None)
    assert m.request_state(req(1, media=5), []) == ("available", None)
    assert m.request_state(req(1, media=3), []) == ("not_found", None)
    assert m.request_state(req(1, media=3), [rec()]) == ("downloading", 75)
    assert m.request_state(req(1, media=3), [rec(), rec(errorMessage="stalled")])[0] == "stalled"      # one bad episode makes the show stalled
    assert m.request_state(req(1, media=4), [])[0] == "partial"
    assert m.request_state(req(1, media=5), [rec(errorMessage="stalled")])[0] == "available"          # a re-download of something already in Plex is not news


def test_queue_records_match_by_tmdb_id_per_service():
    r = req(1, "movie", tmdb=500); s = req(2, "tv", tmdb=700)
    radarr = [{"movie": {"tmdbId": 501}, **rec()}, {"movie": {"tmdbId": 999}, **rec()}]
    sonarr = [{"series": {"tmdbId": 702}, **rec()}, {"series": {"tmdbId": 1}, **rec()}]
    assert len(m.match_records(r, radarr, sonarr)) == 1 and len(m.match_records(s, radarr, sonarr)) == 1


# ------------------------------------------------------------------ handle with a fake service layer
TITLES = {"movie/101": "Example Movie", "movie/102": "Second Example", "movie/103": "Third Example", "tv/203": "Sample Show", "movie/104": "Fourth Example"}


def world(reqs, radarr=(), sonarr=(), seerr_down=False, radarr_down=False, search=None, detail=None):
    async def io(service, path, params):
        if service == "seerr":
            if seerr_down: return None
            if path == "/api/v1/request": return {"results": [r for r in reqs if params.get("filter") != "processing" or r["media"]["status"] == 3]}
            if path == "/api/v1/search": return {"results": search or []}
            key = path.split("/v1/")[1]
            return {"title": TITLES.get(key), "name": TITLES.get(key), "mediaInfo": (detail or {}).get(key)}
        if service == "radarr": return None if radarr_down else {"records": list(radarr)}
        return {"records": list(sonarr)}
    return io


def test_overview_counts_and_names_the_problems():
    reqs = [req(1, media=5), req(2, media=5), req(3, media=3), req(2 + 1 + 1 - 1, media=3, tmdb=100)]
    reqs = [req(1, media=5), req(2, media=3), req(3, media=3), req(4, status=1, media=2)]
    radarr = [{"movie": {"tmdbId": 102}, **rec(errorMessage="The download is stalled with no connections")}, {"movie": {"tmdbId": 103}, **rec()}]
    r = run(m.handle("what's the status of our requests", world(reqs, radarr)))
    assert r.status is Status.SUCCESS
    for part in ("4 most recent requests", "1 is available in Plex", "1 is downloading", "1 is stalled", "1 is waiting for approval", "Stalled: Second Example", "Waiting for approval: Fourth Example"):
        assert part in r.speech, (part, r.speech)
    assert r.telemetry["kind"] == "overview" and r.telemetry["stalled"] == 1
    assert "Example" not in str(r.telemetry)                       # counts only, never titles


def test_problems_and_downloading():
    reqs = [req(2, media=3), req(3, media=3)]
    radarr = [{"movie": {"tmdbId": 102}, **rec(errorMessage="The download is stalled with no connections")}, {"movie": {"tmdbId": 103}, **rec()}]
    r = run(m.handle("is anything stalled", world(reqs, radarr)))
    assert r.speech == "1 title is stalled: Second Example."
    assert run(m.handle("is anything stuck", world([req(3, media=3)], [{"movie": {"tmdbId": 103}, **rec()}]))).speech == "Nothing is stalled or having problems."
    d = run(m.handle("what's downloading", world(reqs, radarr))).speech
    assert "downloading: Third Example" in d and "stalled: Second Example" in d
    assert run(m.handle("what's downloading", world([], []))).speech == "Nothing is downloading right now."


def hit(i, title, status, kind="movie"):
    """A Seerr search result: it carries the media status but NOT the requests (those come from the detail call)."""
    return {"mediaType": kind, "id": i, "title": title, "mediaInfo": {"status": status}}


def test_title_lookup_available_downloading_and_unknown():
    ok = {"movie/101": {"status": 5, "requests": [{"id": 1, "status": 2}]}}
    assert run(m.handle("is Example Movie in Plex yet", world([], search=[hit(101, "Example Movie", 5)], detail=ok))).speech == "Example Movie is available in Plex."
    dl = {"movie/101": {"status": 3, "requests": [{"id": 1, "status": 2}]}}
    radarr = [{"movie": {"tmdbId": 101}, **rec()}]
    assert run(m.handle("is Example Movie in Plex yet", world([], radarr, search=[hit(101, "Example Movie", 3)], detail=dl))).speech == "Example Movie is downloading, about 75 percent done."
    nothing = run(m.handle("is Unknown Thing in Plex yet", world([], search=[])))
    assert nothing.status is Status.NO_MATCH and "Unknown Thing" in nothing.speech


def test_title_known_to_seerr_but_never_requested_and_not_in_plex_is_no_match():
    r = run(m.handle("is Example Movie in Plex yet", world([], search=[hit(101, "Example Movie", 1)], detail={"movie/101": {"status": 1, "requests": []}})))
    assert r.status is Status.NO_MATCH and "don't see Example Movie in the requests" in r.speech
    in_plex = run(m.handle("is Example Movie in Plex yet", world([], search=[hit(101, "Example Movie", 5)], detail={"movie/101": {"status": 5, "requests": []}})))
    assert in_plex.speech == "Example Movie is available in Plex."              # found in the library without a request: still a yes


def test_leading_article_is_matched_loosely():
    r = run(m.handle("is The Example Trilogy in plex yet", world([], search=[hit(101, "Example Trilogy", 5)], detail={"movie/101": {"status": 5, "requests": [{"id": 1, "status": 2}]}})))
    assert r.speech == "Example Trilogy is available in Plex."


def test_ambiguous_titles_ask_which():
    r = run(m.handle("is Example Movie in Plex yet", world([], search=[hit(1, "Example Movie", 5), hit(2, "Example Movies", 3)])))
    assert r.status is Status.AMBIGUOUS and "Example Movie or Example Movies" in r.speech


def test_unreachable_services_are_said_not_guessed():
    r = run(m.handle("what's the status of our requests", world([], seerr_down=True)))
    assert r.status is Status.UNAVAILABLE and "can't reach Seerr" in r.speech and r.speech
    r = run(m.handle("what's the status of our requests", world([req(1, media=3)], radarr_down=True)))
    assert r.status is Status.SUCCESS and "could not reach the download apps" in r.speech
    r = run(m.handle("is anything stalled", world([], radarr_down=True)))
    assert "Nothing is stalled" not in r.speech or "download apps" in r.speech


def test_unrelated_text_is_unsupported_without_speech():
    r = run(m.handle("what time is it", world([])))
    assert r.status is Status.UNSUPPORTED and r.speech is None and r.fallback_candidate


def test_whats_new_lists_recent_additions_only():
    from datetime import datetime, timezone
    now = datetime(2026, 1, 10, 12, tzinfo=timezone.utc)
    def r(i, added): return {**req(i, media=5), "media": {"status": 5, "tmdbId": 100 + i, "mediaAddedAt": added}}
    reqs = [r(1, "2026-01-10T08:00:00.000Z"), r(2, "2026-01-09T08:00:00.000Z"), r(3, "2025-12-01T08:00:00.000Z"), r(4, "2026-01-08T08:00:00.000Z")]
    cfg = m.MediaConfig(now=lambda: now)
    out = run(m.handle("is there anything new on plex", world(reqs), cfg))
    assert out.status is Status.SUCCESS and out.speech.startswith("3 titles were added to Plex in the last 7 days: Example Movie, Second Example and Fourth Example"), out.speech
    assert "Third Example" not in out.speech                                  # the old one is outside the window
    old = run(m.handle("is there anything new on plex", world([r(3, "2025-12-01T08:00:00.000Z")]), cfg))
    assert old.speech == "Nothing new has shown up in Plex in the last 7 days."
    assert run(m.handle("is there anything new on plex", world([], seerr_down=True), cfg)).status is Status.UNAVAILABLE
