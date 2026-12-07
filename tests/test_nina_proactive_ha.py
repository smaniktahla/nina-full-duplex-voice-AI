"""The Home Assistant client against the real auth middleware and dispatcher."""
import asyncio
import os
import sys
import tempfile
os.environ.setdefault("NINA_AUTH_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "ha", "custom_components", "nina_proactive"))
import aiohttp                                                           # noqa: E402
from aiohttp import web                                                  # noqa: E402
from aiohttp.test_utils import TestServer                                # noqa: E402
import auth                                                              # noqa: E402
import proactive                                                         # noqa: E402
from client import NinaClient, normalize_answers                         # noqa: E402


class Endpoint:
    def __init__(self, heard):
        self.heard, self.said = heard, []

    async def announce(self, text, iid):
        self.said.append(text)

    async def ask(self, text, iid, timeout):
        return {"status": "heard", "transcript": self.heard}


def app(dispatcher):
    async def post(request):
        method = dispatcher.ask if request.path.endswith("ask") else dispatcher.announce
        status, reply = await method(await request.json())
        return web.json_response(reply, status=status)

    async def ok(_):
        return web.json_response({"ok": True})
    a = web.Application(middlewares=[auth.middleware])
    a.router.add_post("/api/proactive/ask", post)
    a.router.add_post("/api/proactive/announce", post)
    a.router.add_get("/api/config", ok)
    return a


YES_NO = [{"id": True, "sentences": [True, "go ahead"]}, {"id": False, "sentences": [False]}]     # as unquoted YAML delivers them


def test_yaml_booleans_become_words():
    assert [a["id"] for a in normalize_answers(YES_NO)] == ["yes", "no"]
    assert normalize_answers(YES_NO)[0]["sentences"] == ["yes", "go ahead"]


def test_round_trip_scope_and_failures():
    async def go():
        d = proactive.Dispatcher()
        ep = Endpoint("yes")
        d.register("k", ep)
        server = TestServer(app(d))
        await server.start_server()
        url = str(server.make_url("")).rstrip("/")
        async with aiohttp.ClientSession() as s:
            c = NinaClient(s, url, auth.proactive_token())
            r = await c.ask({"question": "Shall I?", "answers": YES_NO, "target": "k"})
            assert (r["status"], r["answer_id"]) == ("answered", "yes")
            assert (await c.announce({"message": "hi"}))["status"] == "delivered"
            ep.heard = "maybe"
            r = await c.ask({"question": "Shall I?", "answers": YES_NO, "target": "k"})
            assert (r["status"], r["answer_id"]) == ("unmatched", None)
            assert (await c.ask({"question": "", "answers": YES_NO}))["status"] == "invalid"
            assert (await s.get(url + "/api/config", headers={"X-Nina-Service": auth.proactive_token()})).status == 403
            bad = await NinaClient(s, url, "wrong").ask({"question": "q?", "answers": YES_NO})
            assert (bad["status"], bad["answer_id"]) == ("error", None)
            await server.close()
            gone = await c.ask({"question": "q?", "answers": YES_NO})
            assert (gone["status"], gone["answer_id"], gone["reason"]) == ("unavailable", None, "unreachable")
    asyncio.run(go())
