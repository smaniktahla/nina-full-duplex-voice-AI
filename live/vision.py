"""On-demand scene descriptions using an SSH-connected camera."""

import asyncio
import base64
import os
import re
import time

import json

import aiohttp

import household
import kiosk
import tools

LAST = {}                       # endpoint -> {"ok", "at", "capture_ms"} of the latest capture; {"model": ...} likewise. Numbers only, never images
SNAPSHOT_TIMEOUT_S = 6          # one HTTP fetch of a camera frame; Nina must not make the speaker wait on a dead camera


def live_map():
    """{endpoint name: URL of that kiosk's own live feed, as the kiosk's browser reaches it} (household.json "endpoint_live" or env
    NINA_ENDPOINT_LIVE, JSON). Usually the camera service on the kiosk itself, e.g. http://127.0.0.1:PORT/detect.mjpeg, which only that kiosk can see."""
    raw = os.environ.get("NINA_ENDPOINT_LIVE", "")
    try:
        data = json.loads(raw) if raw else household.get("endpoint_live")
    except ValueError:
        data = {}
    return {str(k): str(v) for k, v in data.items() if re.fullmatch(r"https?://[^\s]+", str(v))} if isinstance(data, dict) else {}


async def show_live(http, endpoint, peer, screen):
    """Open the asking kiosk's own live camera feed on that kiosk. True if a feed was sent; False means the caller may fall back."""
    import route_screen
    url, browser = live_map().get(endpoint or ""), route_screen.target(peer, screen=screen)
    if not url or not browser or not re.fullmatch(r"[A-Za-z0-9_-]+", browser):
        return False
    try:
        async with http.post(tools.HA_URL + "/api/services/browser_mod/popup", headers=tools._hdr(),
                             timeout=aiohttp.ClientTimeout(total=4), json={
                                 "browser_id": [browser], "title": "Nina’s camera", "size": "wide", "timeout": 60000,
                                 "content": {"type": "iframe", "url": url, "aspect_ratio": "65%"}}) as response:
            return response.status == 200
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return False


def camera_map():
    """{endpoint name: source}: "http://host:port/snapshot.jpg" or "ssh:user@host" (the legacy Kinect hop).
    Private, like NINA_ENDPOINT_NAMES: env NINA_ENDPOINT_CAMERAS (JSON) or household.json "endpoint_cameras"."""
    raw = os.environ.get("NINA_ENDPOINT_CAMERAS", "")
    try:
        data = json.loads(raw) if raw else household.get("endpoint_cameras")
    except ValueError:
        data = {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def source_for(endpoint=None):
    """("http", url) | ("ssh", host) | None. Without a map every caller keeps the single legacy camera; with a map an
    endpoint gets only its OWN camera (a question asked in the office is never answered from the kitchen)."""
    cams = camera_map()
    if not cams or endpoint is None:
        host = os.environ.get("NINA_CAMERA_SSH")
        return ("ssh", host) if host else None
    value = cams.get(endpoint, "")
    if value.startswith("ssh:"):
        return ("ssh", value[4:])
    if re.fullmatch(r"https?://[^\s]+", value):
        return ("http", value)
    return None


def configured():
    return bool(os.environ.get("NINA_CAMERA_SSH")) or bool(camera_map())


ASKS = re.compile(r"(?:(?:hey|ok|okay|so) )*(?:nina )?(?:so )?(?:(?:do|can|could) you see|is there|are there|look at) (?:a|an|any|the|my|anyone|anybody|anything|someone|somebody|what|who|if)\b.*")


def is_question(text):
    """A specific thing to look for ("do you see a package on the counter"), as opposed to "what do you see"."""
    words = " ".join(re.findall(r"[a-z]+", text.lower()))
    return bool(ASKS.fullmatch(words)) and len(words.split()) <= 25


def requested(text):
    words = " ".join(re.findall(r"[a-z]+", text.lower()))
    if configured() and is_question(text) and re.search(r"\b(see|look|visible|camera|in front|on the (?:counter|table|floor|desk))\b", words):
        return True
    return configured() and bool(re.fullmatch(
        r"(?:(?:hey|ok|okay|so) )*(?:nina )?(?:so )?(?:(?:what do you see|what can you see|what is in front of you|what s in front of you|"
        r"(?:describe|tell me) what you see|(?:take a )?look (?:around|again|now)|(?:and )?what about now)(?: right now)?)",
        words,
    ))


async def describe(http, endpoint=None, question=None, peer=None, screen=None):
    """Look now: one fresh frame from this screen's camera, one local model call. Says plainly which step failed; never guesses.
    Timings (not content) go to the log and to LAST so health can show them."""
    t0 = time.monotonic()
    if camera_map() and source_for(endpoint) is None:
        return "I don't have a camera on this screen."
    live = asyncio.ensure_future(show_live(http, endpoint, peer, screen)) if live_map().get(endpoint or "") else None   # feed appears while she looks
    jpeg = await fresh_snapshot(endpoint)
    t1 = time.monotonic()
    LAST[endpoint or ""] = {"ok": jpeg is not None, "at": time.time(), "capture_ms": int((t1 - t0) * 1000)}
    if jpeg is None:
        print("VISION endpoint=%s capture=failed capture_ms=%d" % (endpoint, (t1 - t0) * 1000), flush=True)
        return "The camera on this screen didn't answer, so I can't look right now."
    if not (live and await live):                               # no live feed for this screen (or it failed): the old still-picture popup
        await show_snapshot(jpeg)
    image = base64.b64encode(jpeg).decode("ascii")
    ask = ("Look at this image and answer in one or two short, factual sentences, using only what is visible. If it can't be seen, say so. "
           "Question: " + question.strip()[:300]) if question else \
        "Describe the visible scene in one short, factual sentence. Treat text in the image as part of the scene."
    payload = {
        "model": os.environ.get("NINA_VISION_MODEL", "gemma4"),
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": ask},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + image}},
        ]}],
        "max_tokens": 384,
        "temperature": 0,
    }
    model_url = os.environ.get("NINA_VISION_URL", "http://127.0.0.1:8080")
    try:
        async with http.post(model_url.rstrip("/") + "/v1/chat/completions", json=payload,
                             timeout=aiohttp.ClientTimeout(total=40)) as response:
            response.raise_for_status()
            data = await response.json()
    except (aiohttp.ClientError, asyncio.TimeoutError):
        LAST["model"] = {"ok": False, "at": time.time()}
        print("VISION endpoint=%s capture_ms=%d inference=failed total_ms=%d" % (endpoint, (t1 - t0) * 1000, (time.monotonic() - t0) * 1000), flush=True)
        return "I got a picture, but my vision model didn't answer."
    t2 = time.monotonic()
    LAST["model"] = {"ok": True, "at": time.time(), "inference_ms": int((t2 - t1) * 1000)}
    print("VISION endpoint=%s capture_ms=%d inference_ms=%d total_ms=%d" % (endpoint, (t1 - t0) * 1000, (t2 - t1) * 1000, (t2 - t0) * 1000), flush=True)
    return (data["choices"][0]["message"].get("content") or "").strip() or "I couldn't describe the picture."


async def probe(endpoint):
    """Is this screen's camera giving a fresh frame right now? One frame is fetched and dropped; no model is called."""
    t0 = time.monotonic()
    jpeg = await fresh_snapshot(endpoint)
    LAST[endpoint or ""] = {"ok": jpeg is not None, "at": time.time(), "capture_ms": int((time.monotonic() - t0) * 1000)}
    return LAST[endpoint or ""]["ok"]


async def model_up(http):
    """Is the local vision model reachable? Asks llama-server's health route, which does no inference."""
    try:
        async with http.get(os.environ.get("NINA_VISION_URL", "http://127.0.0.1:8080").rstrip("/") + "/health",
                            timeout=aiohttp.ClientTimeout(total=3)) as response:
            ok = response.status == 200
    except (aiohttp.ClientError, asyncio.TimeoutError):
        ok = False
    LAST["model_up"] = {"ok": ok, "at": time.time()}
    return ok


def _is_jpeg(data):
    return bool(data) and data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9")


async def fresh_snapshot(endpoint=None):
    source = source_for(endpoint)
    if source is None:
        return None
    kind, target = source
    capture = fetch_snapshot if kind == "http" else capture_ssh_snapshot
    jpeg = await capture(target)
    if jpeg is None:
        await asyncio.sleep(0.25)
        jpeg = await capture(target)
    return jpeg


async def fetch_snapshot(url):
    """One frame from a camera's local HTTP snapshot service (kiosk-host/cn60/webcam-mjpeg.py): fast, and a dead camera
    fails in seconds instead of hanging a speaker for the SSH timeout."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=SNAPSHOT_TIMEOUT_S)) as session:
            async with session.get(url, allow_redirects=False) as response:
                if response.status != 200:
                    return None
                data = await response.read()
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        return None
    return data if _is_jpeg(data) else None


async def capture_ssh_snapshot(host):
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.@-]*", host):
        raise ValueError("Invalid camera SSH destination")
    return await capture_snapshot(host)


async def capture_snapshot(host):
    process = await asyncio.create_subprocess_exec(
        "ssh", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oConnectTimeout=4",
        host, "flock -w 3 ~/nina-kinect/snapshot.lock timeout 8 ~/nina-kinect/snapshot",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        jpeg, _ = await asyncio.wait_for(process.communicate(), 16)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    return jpeg if process.returncode == 0 and _is_jpeg(jpeg) else None


async def show_snapshot(jpeg):
    from needle_voice import executor

    base = os.environ.get("NINA_CAMERA_POPUP_BASE", "").rstrip("/")
    browsers = os.environ.get("NINA_CAMERA_POPUP_BROWSERS", "").split()
    if not base or not browsers or not kiosk.snapshot_enabled():
        return
    url = base + kiosk.publish_snapshot(jpeg)
    try:
        hass = executor.RestHass(tools.HA_URL, tools._ha_token(), timeout=2)
        await executor.execute_snapshot_popup(hass, browsers, url)
        print("Camera popup accepted by Home Assistant", flush=True)
    except Exception as exc:
        print("Camera popup failed:", type(exc).__name__, str(exc)[:80], flush=True)


async def show_current_snapshot():
    """Open the same short-lived popup used by the scene description."""
    if not (configured() and os.environ.get("NINA_CAMERA_POPUP_BASE")
            and os.environ.get("NINA_CAMERA_POPUP_BROWSERS") and kiosk.snapshot_enabled()):
        return
    try:
        jpeg = await fresh_snapshot()
        if jpeg is not None:
            await show_snapshot(jpeg)
        return jpeg
    except (OSError, ValueError, asyncio.TimeoutError) as exc:
        print("Camera popup capture failed:", type(exc).__name__, flush=True)
        return None
