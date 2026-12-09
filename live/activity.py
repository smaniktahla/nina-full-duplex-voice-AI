"""Is anyone actually using the voice server right now? Kiosk browsers stay connected all day (asleep, waiting for the wake word), so
"clients connected" says nothing about use. A connection is BUSY when its session is not DORMANT, or it has pending tasks or jobs.
GET /api/activity -> {"clients": n, "busy": n}   (any signed-in user or the service token; counts only, no content)."""
from aiohttp import web

_SESSIONS = set()


def register(s):
    _SESSIONS.add(s)


def unregister(s):
    _SESSIONS.discard(s)


def busy(s):
    try:
        return s.sess.state != "DORMANT" or bool(s.sess.pending_tasks()) or bool(s.jobs)
    except Exception:                                                # noqa: BLE001 - unknown state counts as busy: never deploy over a doubt
        return True


def snapshot():
    return {"clients": len(_SESSIONS), "busy": sum(1 for s in list(_SESSIONS) if busy(s))}


async def handler(request):
    return web.json_response(snapshot())


def add_routes(app):
    app.router.add_get("/api/activity", handler)
