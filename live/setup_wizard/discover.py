"""Ask Home Assistant what exists so the wizard can offer pickers instead of free text. Returns ids and friendly names only (no states, no attributes)."""
import aiohttp

CAP = 500
TIMEOUT = aiohttp.ClientTimeout(total=12)


async def fetch(session, ha_url, token):
    h = {"Authorization": "Bearer " + token}
    async with session.get(ha_url + "/api/states", headers=h, allow_redirects=False, timeout=TIMEOUT) as r:
        if r.status != 200:
            raise RuntimeError("Home Assistant answered HTTP %s (check URL and token)" % r.status)
        states = await r.json()
    services = []
    try:
        async with session.get(ha_url + "/api/services", headers=h, allow_redirects=False, timeout=TIMEOUT) as r:
            if r.status == 200:
                services = await r.json()
    except Exception:                                                # noqa: BLE001 - phone list is optional
        pass
    return summarize(states, services)


def summarize(states, services):
    def pick(pred):
        out = [{"id": s["entity_id"], "name": (s.get("attributes") or {}).get("friendly_name") or s["entity_id"]} for s in states if pred(s["entity_id"])]
        return sorted(out, key=lambda x: x["id"])[:CAP]
    notify = next((s.get("services") or {} for s in services if s.get("domain") == "notify"), {})
    return {
        "calendars": pick(lambda e: e.startswith("calendar.")),
        "weather": pick(lambda e: e.startswith("weather.")),
        "forecast_sensors": pick(lambda e: e.startswith("sensor.") and "forecast" in e),
        "browser_paths": pick(lambda e: e.startswith("sensor.") and e.endswith("_browser_path")),
        "scripts": pick(lambda e: e.startswith("script.")),
        "devices": pick(lambda e: e.split(".")[0] in ("light", "switch", "media_player")),
        "phones": sorted(n for n in notify if n.startswith("mobile_app_"))[:50],
    }
