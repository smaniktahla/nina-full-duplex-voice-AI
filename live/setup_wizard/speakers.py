"""Phase 4: read-only speaker-recognition status for the wizard. Recording and voiceprint building stay in the existing admin
enrollment card on the main page (/api/speakers/*); this only reports readiness and who is enrolled. No audio or embeddings are returned."""
import os


def status():
    from speaker_id import store, web as sweb
    py = sweb.SPEAKER_PY
    try:
        profiles = [{"id": p.get("speaker_id"), "name": p.get("display_name") or p.get("speaker_id"), "role": p.get("role"),
                     "samples": p.get("enrollment_samples")} for p in store.list_profiles()]
    except Exception:                                                  # noqa: BLE001
        profiles = []
    try:
        secs = {k: round(v.get("enroll", 0)) for k, v in sweb.seconds().items()}
    except Exception:                                                  # noqa: BLE001
        secs = {}
    enrolled = {p["id"] for p in profiles}
    pending = [{"id": k, "seconds": s} for k, s in sorted(secs.items()) if k not in enrolled and s]
    return {"enabled": os.environ.get("SPEAKER_ID", "on") != "off", "python_ok": os.path.exists(py), "python": py,
            "profiles": profiles, "pending": pending, "audio_dir": store.audio_root()}
