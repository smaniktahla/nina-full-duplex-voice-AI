"""Phase 2: validation for the household keys that name Home Assistant things (calendars, weather, routines, kiosks, schedule ...).

Shapes match what live/tools.py, live/routines.py and live/schedule_ops consume; see household.DEFAULTS for the one-line meaning of each key.
Unknown sub-fields already in the file are preserved by core.plan (see preserve()), so hand-edited extras survive a wizard save.
"""
import re

ENTITY = re.compile(r"^([a-z_]+)\.([a-z0-9_]+)$")
SPEAKER = re.compile(r"^[a-z0-9_]{1,24}$")
ROUTINE_NAMES = ("morning", "night")
ROUTINE_DOMAINS = ("light", "switch", "media_player")
REPORTS = ("weather", "calendar")
HOME_KEYS = ("calendars", "calendar_exclude", "weather_entity", "forecast_today_sensor", "forecast_tomorrow_sensor", "kiosk_targets",
             "agenda_hold_s", "places", "stt_vocabulary", "phone_notify_service", "routines", "schedule", "docmost_parent_id", "ha_lexicon_ssh")


def _ent(v, *domains):
    m = ENTITY.match(v) if isinstance(v, str) else None
    return bool(m) and m.group(1) in domains


def _text(v, n):
    return isinstance(v, str) and 0 < len(v.strip()) <= n and "\n" not in v


def _ent_list(v, *domains):
    if not isinstance(v, list) or len(v) > 200 or not all(_ent(x, *domains) for x in v):
        raise ValueError("must be a list of %s entity ids" % "/".join(domains))
    return list(dict.fromkeys(v))


def _routines(v):
    if not isinstance(v, dict) or not set(v) <= set(ROUTINE_NAMES):
        raise ValueError("routines are limited to: " + ", ".join(ROUTINE_NAMES))
    out = {}
    for name, r in v.items():
        if not isinstance(r, dict):
            raise ValueError("%s must be an object" % name)
        o = {}
        if r.get("script"):
            if not _ent(r["script"], "script"):
                raise ValueError("%s: script must be a script.* entity" % name)
            o["script"] = r["script"]
        for act in ("turn_on", "turn_off"):
            if r.get(act):
                o[act] = _ent_list(r[act], *ROUTINE_DOMAINS)
        if "script" in o and ("turn_on" in o or "turn_off" in o):
            raise ValueError("%s: use either a script or device lists, not both" % name)
        rep = r.get("report") or []
        if not isinstance(rep, list) or not set(rep) <= set(REPORTS):
            raise ValueError("%s: report may contain only %s" % (name, ", ".join(REPORTS)))
        if rep:
            o["report"] = list(dict.fromkeys(rep))
        if o:
            out[name] = o
    return out


def _schedule(v):
    if not isinstance(v, dict):
        raise ValueError("must be an object")
    out = {}
    cals = v.get("calendars") or {}
    if not isinstance(cals, dict) or not all(SPEAKER.match(str(k).lower()) and _ent(e, "calendar") for k, e in cals.items()):
        raise ValueError("calendars: alias -> calendar.* entity")
    cals = {str(k).lower(): e for k, e in cals.items()}
    if cals:
        out["calendars"] = cals
    labels = v.get("labels") or {}
    if not isinstance(labels, dict) or not all(_ent(k, "calendar") and _text(s, 60) for k, s in labels.items()):
        raise ValueError("labels: calendar.* entity -> spoken name (max 60 chars)")
    if labels:
        out["labels"] = labels
    sp = v.get("speaker_calendars") or {}
    if not isinstance(sp, dict) or not all(SPEAKER.match(str(k).lower()) and _ent(e, "calendar") for k, e in sp.items()):
        raise ValueError("speaker_calendars: speaker id -> calendar.* entity")
    if sp:
        out["speaker_calendars"] = {str(k).lower(): e for k, e in sp.items()}
    d = v.get("default_calendar") or ""
    if d:
        if not (str(d).lower() in cals or _ent(d, "calendar")):
            raise ValueError("default_calendar must be one of the aliases or a calendar.* entity")
        out["default_calendar"] = d
    return out


def _places(v):
    if not isinstance(v, dict) or len(v) > 100 or not all(_text(k, 60) and isinstance(s, str) and len(s) <= 120 and "\n" not in s for k, s in v.items()):
        raise ValueError("places: name (max 60) -> search text (max 120, may be empty)")
    return {k.strip(): s.strip() for k, s in v.items()}


def _kiosks(v):
    if not isinstance(v, dict) or len(v) > 20 or not all(re.match(r"^[A-Za-z0-9 _-]{1,40}$", str(k)) and _ent(s, "sensor") for k, s in v.items()):
        raise ValueError("kiosk_targets: display name -> sensor.* entity")
    return dict(v)


def _words(v):
    if not isinstance(v, list) or len(v) > 300 or not all(_text(w, 40) for w in v):
        raise ValueError("must be a list of words or names (max 40 chars each)")
    return list(dict.fromkeys(w.strip() for w in v))


def _one(*domains):
    def f(v):
        if v != "" and not _ent(v, *domains):
            raise ValueError("must be a %s.* entity id (or blank)" % "/".join(domains))
        return v
    return f


def _hold(v):
    n = int(v)
    if not 5 <= n <= 600:
        raise ValueError("seconds, 5-600")
    return n


def _notify(v):
    if v != "" and not re.match(r"^mobile_app_[a-z0-9_]+$", str(v)):
        raise ValueError("must look like mobile_app_<phone> (or blank)")
    return v


def _short(n):
    def f(v):
        if not isinstance(v, str) or len(v) > n or "\n" in v:
            raise ValueError("text up to %d characters" % n)
        return v.strip()
    return f


VALIDATORS = {
    "calendars": lambda v: _ent_list(v, "calendar"),
    "calendar_exclude": _words,
    "weather_entity": _one("weather"), "forecast_today_sensor": _one("sensor"), "forecast_tomorrow_sensor": _one("sensor"),
    "kiosk_targets": _kiosks, "agenda_hold_s": _hold, "places": _places, "stt_vocabulary": _words,
    "phone_notify_service": _notify, "routines": _routines, "schedule": _schedule,
    "docmost_parent_id": _short(80), "ha_lexicon_ssh": _short(200),
}


def validate_home(values):
    clean, errors = {}, {}
    for k, v in values.items():
        try:
            clean[k] = VALIDATORS[k](v)
        except (ValueError, TypeError) as e:
            errors[k] = str(e) or "invalid"
    return clean, errors


def preserve(old, new):
    """Keep fields the wizard does not model (hand-edited extras): new wins on known fields, old-only fields survive. One level, and one more for routines."""
    if not isinstance(old, dict) or not isinstance(new, dict):
        return new
    out = dict(old)
    for k, v in new.items():
        out[k] = preserve(old.get(k), v) if isinstance(v, dict) and isinstance(old.get(k), dict) and k in ROUTINE_NAMES else v
    for k in [k for k in old if k not in new and k in ("calendars", "labels", "speaker_calendars", "default_calendar", "script", "turn_on", "turn_off", "report")]:
        out.pop(k)                                                  # modelled fields removed in the UI are removed, not resurrected
    return out
