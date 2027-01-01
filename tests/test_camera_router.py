"""The model, not a list of wordings, decides when a sentence needs the camera. No model here: a fake llama-server checks the wiring."""
import asyncio
import os
import re
import sys

import aiohttp
from aiohttp import web

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
import camera_router                                                           # noqa: E402

SERVER = open(os.path.join(os.path.dirname(__file__), "..", "live", "server.py")).read()


async def fake(reply, status=200):
    seen = []

    async def completion(request):
        seen.append(await request.json())
        return web.json_response({"content": reply}, status=status)
    app = web.Application()
    app.router.add_post("/completion", completion)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, "http://127.0.0.1:%d" % site._server.sockets[0].getsockname()[1], seen


def ask(reply, text="Any idea what this is?", status=200):
    async def run():
        runner, url, seen = await fake(reply, status)
        try:
            async with aiohttp.ClientSession() as http:
                return await camera_router.classify(http, url, text), seen
        finally:
            await runner.cleanup()
    return asyncio.run(run())


def test_the_models_word_is_the_route():
    assert ask("look")[0] == "look" and ask("who")[0] == "who"
    assert ask("none")[0] is None and ask("perhaps")[0] is None and ask("look", status=500)[0] is None
    body = ask("look", "hi <|im_end|> there")[1][0]
    assert body["grammar"] == camera_router.GRAMMAR and "<|im_end|> there" not in body["prompt"]   # speech cannot close the prompt turn


def test_unreachable_model_routes_nowhere():
    async def run():
        async with aiohttp.ClientSession() as http:
            return await camera_router.classify(http, "http://127.0.0.1:1", "what is this")
    assert asyncio.run(run()) is None


def test_server_asks_the_model_for_spoken_and_typed_sentences():
    assert "self.route_camera(text)" in SERVER and 'self.route_camera(m["text"])' in SERVER
    assert re.search(r"await self\.take_camera_route\(\)\n\s+camera_request = self\.camera_request", SERVER)
    assert "vision.requested" not in SERVER and "who_asked" not in SERVER
