"""'What do you see?' uses the camera of the screen that asked, and a dead camera fails fast with an honest message."""
import asyncio
import os
import sys
from unittest.mock import AsyncMock, patch

from aiohttp import web

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
import vision

JPEG = b"\xff\xd8synthetic-frame\xff\xd9"          # not a picture: only the JPEG markers matter to the code under test


def env(**kw):
    base = {"NINA_CAMERA_SSH": "", "NINA_ENDPOINT_CAMERAS": ""}
    base.update(kw)
    return patch.dict(os.environ, base)


async def serve(status=200, body=JPEG, delay=0.0):
    hits = []

    async def handler(request):
        hits.append(request.path)
        if delay:
            await asyncio.sleep(delay)
        return web.Response(status=status, body=body, content_type="image/jpeg")

    app = web.Application()
    app.router.add_get("/snapshot.jpg", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}/snapshot.jpg", hits


def test_each_endpoint_gets_its_own_camera():
    async def run():
        office, office_url, office_hits = await serve()
        try:
            cams = f'{{"office": "{office_url}", "kitchen": "ssh:someone@kitchen-host"}}'
            with env(NINA_ENDPOINT_CAMERAS=cams):
                assert vision.source_for("office") == ("http", office_url)
                assert vision.source_for("kitchen") == ("ssh", "someone@kitchen-host")
                assert vision.source_for("laptop") is None                # mapped households: no borrowed camera
                assert await vision.fresh_snapshot("office") == JPEG
                assert office_hits == ["/snapshot.jpg"]
        finally:
            await office.cleanup()
    asyncio.run(run())


def test_without_a_map_everyone_keeps_the_single_camera():
    with env(NINA_CAMERA_SSH="someone@kitchen-host"):
        assert vision.source_for("office") == ("ssh", "someone@kitchen-host")
        assert vision.source_for(None) == ("ssh", "someone@kitchen-host")
        assert vision.configured()
    with env():
        assert vision.source_for("office") is None and not vision.configured()


def test_requested_needs_some_camera_and_the_exact_phrase():
    with env():
        assert not vision.requested("what do you see")
    with env(NINA_ENDPOINT_CAMERAS='{"office": "http://127.0.0.1:1/snapshot.jpg"}'):
        assert vision.requested("What do you see right now?")
        assert not vision.requested("what do you see in the office")        # named places go to the Frigate path


def test_screen_without_a_camera_says_so_and_fetches_nothing():
    async def run():
        with env(NINA_ENDPOINT_CAMERAS='{"office": "http://127.0.0.1:1/snapshot.jpg"}'), \
             patch.object(vision, "fresh_snapshot", new_callable=AsyncMock) as snap:
            assert "don't have a camera on this screen" in await vision.describe(None, "laptop")
            snap.assert_not_awaited()
    asyncio.run(run())


def test_dead_or_bad_camera_fails_fast_and_honestly():
    async def run():
        down, down_url, hits = await serve(status=503)
        junk, junk_url, _ = await serve(body=b"<html>not a picture</html>")
        slow, slow_url, _ = await serve(delay=2)
        try:
            with patch.object(vision, "SNAPSHOT_TIMEOUT_S", 0.3):
                for url in (down_url, junk_url, slow_url, "http://127.0.0.1:1/snapshot.jpg"):
                    with env(NINA_ENDPOINT_CAMERAS='{"office": "%s"}' % url):
                        assert await vision.fresh_snapshot("office") is None
                        assert "didn't answer" in await vision.describe(None, "office")
            assert hits.count("/snapshot.jpg") >= 2                           # one retry before giving up
        finally:
            for r in (down, junk, slow):
                await r.cleanup()
    asyncio.run(run())


def test_describe_uses_the_vision_model_and_survives_it_being_down():
    async def run():
        office, url, _ = await serve()
        try:
            with env(NINA_ENDPOINT_CAMERAS='{"office": "%s"}' % url, NINA_VISION_URL="http://127.0.0.1:1"), \
                 patch.object(vision, "show_snapshot", new_callable=AsyncMock):
                import aiohttp
                async with aiohttp.ClientSession() as http:
                    assert "vision model didn't answer" in await vision.describe(http, "office")
        finally:
            await office.cleanup()
    asyncio.run(run())


def test_specific_questions_are_looks_and_reach_the_model():
    with env(NINA_CAMERA_SSH="someone@kitchen-host"):
        assert vision.requested("Do you see a package on the counter?") and vision.is_question("Do you see a package on the counter?")
        assert vision.requested("what about now") and vision.requested("Hey, look again")
        assert not vision.requested("is there a meeting tomorrow")           # no visual cue: not a look
        assert not vision.is_question("what do you see")


def test_failures_are_reported_by_step_and_timed():
    async def run():
        runner, url, _ = await serve(status=503)
        try:
            with env(NINA_ENDPOINT_CAMERAS='{"office": "%s"}' % url):
                out = await vision.describe(None, "office")
                assert "didn't answer" in out                              # capture failed: says so, invents nothing
                assert vision.LAST["office"]["ok"] is False
        finally:
            await runner.cleanup()
    asyncio.run(run())


def test_live_feed_goes_to_the_asking_kiosk_only():
    async def run():
        sent = []

        class Http:
            def post(self, url, **kw):
                sent.append(kw["json"])
                outer = self

                class Ctx:
                    async def __aenter__(self_):
                        return type("R", (), {"status": 200})()

                    async def __aexit__(self_, *a):
                        return False
                return Ctx()

        live = '{"office": "http://127.0.0.1:8769/detect.mjpeg", "kitchen": "http://127.0.0.1:8768/detect.mjpeg"}'
        with env(NINA_ENDPOINT_LIVE=live), patch("route_screen.target", return_value="kitchen_browser"):
            assert await vision.show_live(Http(), "kitchen", "10.0.0.5", None) is True
            assert sent[0]["browser_id"] == ["kitchen_browser"] and sent[0]["content"]["type"] == "picture" and sent[0]["content"]["image"].endswith(":8768/detect.mjpeg")
            assert await vision.show_live(Http(), "laptop", "10.0.0.6", None) is False     # no feed configured: caller falls back
            assert len(sent) == 1
    asyncio.run(run())
