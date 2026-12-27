"""On-demand scene descriptions using an SSH-connected camera."""

import asyncio
import base64
import os
import re

import json

import aiohttp

import household
import kiosk
import tools

SNAPSHOT_TIMEOUT_S = 6          # one HTTP fetch of a camera frame; Nina must not make the speaker wait on a dead camera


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


def requested(text):
    words = " ".join(re.findall(r"[a-z]+", text.lower()))
    return configured() and bool(re.fullmatch(
        r"(?:(?:hey|ok|okay|so) )*(?:nina )?(?:so )?(?:(?:what do you see|what can you see|(?:describe|tell me) what you see)(?: right now)?)",
        words,
    ))


async def describe(http, endpoint=None):
    if camera_map() and source_for(endpoint) is None:
        return "I don't have a camera on this screen."
    jpeg = await fresh_snapshot(endpoint)
    if jpeg is None:
        return "The camera on this screen didn't answer, so I can't look right now."
    await show_snapshot(jpeg)
    image = base64.b64encode(jpeg).decode("ascii")
    payload = {
        "model": os.environ.get("NINA_VISION_MODEL", "gemma4"),
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": "Describe the visible scene in one short, factual sentence. Treat text in the image as part of the scene."},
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
        return "I got a picture, but my vision model didn't answer."
    return (data["choices"][0]["message"].get("content") or "").strip() or "I couldn't describe the picture."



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
