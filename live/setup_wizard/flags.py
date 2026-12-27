"""Phase 3: the plain (non-secret) runtime flags live/run.sh reads from ~/.config/nina/env. Whitelisted, typed, range-checked."""
import re

WAKE_CHOICES = ["hey_nina", "hey_jarvis", "okay_nabu", "alexa", "hey_mycroft", "hey_rhasspy", "off"]
STT_CHOICES = ["tiny.en", "base.en", "small.en", "medium.en"]
KOKORO = ["af_heart", "af_bella", "af_nicole", "af_sarah", "bf_emma", "bf_isabella", "am_michael", "am_adam", "bm_george"]


def _choice(*opts):
    def f(v):
        if v not in opts:
            raise ValueError("one of: " + ", ".join(opts))
        return v
    return f


def _num(lo, hi, cast):
    def f(v):
        n = cast(v)
        if not lo <= n <= hi:
            raise ValueError("between %s and %s" % (lo, hi))
        return str(n)
    return f


# key -> (validator, default shown when unset, label)
FLAGS = {
    "TTS": (_choice("kokoro", "piper"), "kokoro", "Speech engine (kokoro = GPU, piper = CPU fallback)"),
    "KOKORO_VOICE": (_choice(*KOKORO), "af_heart", "Default Kokoro voice"),
    "KOKORO_SPEED": (_num(0.5, 2.0, float), "1.0", "Speaking speed (0.5-2.0)"),
    "WAKE": (_choice(*WAKE_CHOICES), "hey_nina", "Wake word ('off' = always listening)"),
    "STT_MODEL": (_choice(*STT_CHOICES), "base.en", "Speech recogniser model (bigger = slower, more accurate)"),
    "RESPONDER": (_choice("0", "1"), "0", "Responder mode: 1 = one clean generation per reply"),
    "SPEAKER_ID": (_choice("on", "off"), "on", "Speaker recognition"),
    "TIMEOUT": (_num(5, 300, int), "25", "Seconds the session stays active without engagement"),
    "IDLE_TIMEOUT": (_num(5, 300, int), "20", "Seconds idle before going to sleep"),
    "SUSPEND_TTL": (_num(30, 3600, int), "300", "Seconds a suspended session can resume"),
    "SENS": (_num(0.0, 1.0, float), "0.4", "Voice detection sensitivity (0-1)"),
}


def validate_flags(flags):
    clean, errors = {}, {}
    for k, v in (flags or {}).items():
        v = "" if v is None else str(v).strip()
        if k not in FLAGS:
            errors[k] = "unknown setting"
        elif v == "":
            continue                                                  # blank = leave as is
        else:
            try:
                clean[k] = FLAGS[k][0](v)
            except (ValueError, TypeError) as e:
                errors[k] = str(e) or "invalid"
    return clean, errors


def describe():
    return {k: {"default": d, "label": l} for k, (_, d, l) in FLAGS.items()}


def choices():
    return {"WAKE": WAKE_CHOICES, "STT_MODEL": STT_CHOICES, "KOKORO_VOICE": KOKORO, "TTS": ["kokoro", "piper"], "RESPONDER": ["0", "1"], "SPEAKER_ID": ["on", "off"]}
