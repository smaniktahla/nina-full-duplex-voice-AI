"""Who is at this screen? Voice and camera evidence for the current conversation only.

On the screens listed in face_match_screens, one frame from that screen's own camera (endpoint_cameras) goes to the local
CompreFace service while the voice is being labelled. Nothing is stored: no frame, embedding or score. Faces that match no
enrolled person are only counted. The result informs the reply; it never grants anything. See design: identity-fusion."""
import json
import os
import re

import face_identity
import household
import vision

FACE_TTL_S = 15                 # a camera result answers for this long


def screens():
    raw = os.environ.get("NINA_FACE_SCREENS", "")
    value = raw.split() if raw else household.get("face_match_screens")
    return {str(v) for v in value} if isinstance(value, list) else set()


def _host():
    host = os.environ.get("NINA_COMPREFACE_SSH", "")
    return host if re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.@-]*", host) else ""


def enabled(endpoint):
    """Opted in, with its OWN mapped camera (never the shared legacy camera: that could be another room)."""
    return endpoint in screens() and endpoint in vision.camera_map() and bool(_host())


async def look(endpoint):
    """One entry per face in view: the enrolled name if clearly matched, else None. None overall = no result."""
    try:
        jpeg = await vision.fresh_snapshot(endpoint)
        if jpeg is None:
            return None
        faces = await face_identity.match_faces(jpeg, _host())
        if faces is None:
            return None
        return [face_identity.confirmed_candidate([f]) for f in faces]
    except (OSError, ValueError, TypeError, KeyError, TimeoutError, json.JSONDecodeError) as error:
        print("face match unavailable:", type(error).__name__, flush=True)
        return None


def fuse(voice, faces):
    """(name, level). level: confident | heard | seen | conflict | unknown."""
    faces = faces or []
    seen = [f for f in faces if f]
    if voice:
        if any(f.casefold() == voice.casefold() for f in seen):
            return voice, "confident" if len(faces) == 1 else "heard"      # several faces: visible is not "the one speaking"
        if seen:
            return "", "conflict"
        return voice, "heard"
    if len(faces) == 1 and seen:
        return seen[0][:1].upper() + seen[0][1:], "seen"
    return "", "unknown"
