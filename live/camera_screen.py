"""Show the configured camera's live view on a registered screen."""
import os
import re
from urllib.parse import quote, urlsplit, urlunsplit

import asyncio
import frigate_vision

import aiohttp
import route_screen
import tools


def requested(text):
    words = " ".join(re.findall(r"[a-z]+", text.lower()))
    return bool(os.environ.get("NINA_CAMERA_LIVE_URL") and re.fullmatch(
        r"(?:(?:hey )?nina )?(?:show me what you see(?: right now)?|show me the live (?:camera|feed))",
        words,
    ))


async def show(http, peer, screen=None, camera=None):
    url = os.environ.get("NINA_CAMERA_LIVE_URL", "")
    title = "Kinect live view"
    if camera:
        allowed = await asyncio.to_thread(frigate_vision.list_cameras)
        if camera not in allowed:
            return "That camera isn't available for live viewing."
        parsed = urlsplit(frigate_vision.frigate_url())
        url = urlunsplit((parsed.scheme, parsed.netloc, "/", "", quote(camera, safe="")))
        title = camera.replace("_", " ") + " live view"
    if not url:
        return "The live camera view isn't configured."
    browser = route_screen.target(peer, screen=screen)
    if not browser:
        return "I couldn't identify this screen for the live camera view."
    sensor = "sensor." + browser.lower().replace("-", "_") + "_browser_path"
    _, io, _ = tools.display_env(http)
    if await io.get_state(sensor) in (None, "", "unavailable", "unknown"):
        return "This screen isn't connected to Home Assistant."
    async with http.post(tools.HA_URL + "/api/services/browser_mod/popup", headers=tools._hdr(),
                         timeout=aiohttp.ClientTimeout(total=4), json={
                             "browser_id": [browser], "title": title, "size": "wide",
                             "timeout": 60000,
                             "content": {"type": "iframe", "url": url,
                                         "aspect_ratio": "65%"},
                         }) as response:
        if response.status != 200:
            return "I couldn't open the live camera view."
    return "I sent the live camera view to this screen."


async def answer(http, peer, text, screen=None):
    """Pair current named-camera answers with that camera's live view."""
    cameras = await asyncio.to_thread(frigate_vision.cameras_in, text)
    decision = await asyncio.to_thread(frigate_vision.choose_tool, text)
    current = len(cameras) == 1 and decision["tool"] == "analyze_camera_image"
    explicit = bool(re.search(r"\b(show me|show the|open the|bring up|pull up)\b", text, re.I))
    if current and explicit:
        return await show(http, peer, screen, camera=cameras[0])
    if current:
        result, _ = await asyncio.gather(
            asyncio.to_thread(frigate_vision.answer, text),
            show(http, peer, screen, camera=cameras[0]),
            return_exceptions=True,
        )
        if isinstance(result, BaseException):
            return "I couldn't describe that camera right now."
        return result
    return await asyncio.to_thread(frigate_vision.answer, text)
