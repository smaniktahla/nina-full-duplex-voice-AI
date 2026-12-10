"""Setup wizard: validation, private-file writer (backups, modes, secrets hidden), routes and admin gating."""
import asyncio, json, os, stat, sys, tempfile
D = tempfile.mkdtemp()
os.environ["NINA_AUTH_DIR"] = D
os.environ["NINA_HOUSEHOLD"] = os.path.join(D, "household.json")
os.environ["NINA_ENV"] = os.path.join(D, "env")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
import auth                                                                    # noqa: E402
from setup_wizard import core, web as sweb                                     # noqa: E402
from aiohttp import web                                                        # noqa: E402
from aiohttp.test_utils import TestClient, TestServer                          # noqa: E402

H = {"X-Nina-CSRF": "1"}
PW = "longenoughpw1"


def reset():
    for f in (os.environ["NINA_HOUSEHOLD"], os.environ["NINA_ENV"], auth.USERS):
        if os.path.exists(f):
            os.remove(f)
    for f in os.listdir(D):
        if ".bak-" in f:
            os.remove(os.path.join(D, f))


def test_validate_rejects_bad_values():
    _, e = core.validate({"ha_url": "ftp://x", "wake_port": "99999", "timezone": "Mars/Base", "wake_host": "a b", "nope": 1,
                          "searx_url": "http://u:p@h"})
    assert set(e) == {"ha_url", "wake_port", "timezone", "wake_host", "nope", "searx_url"}
    c, e = core.validate({"ha_url": "http://ha.local:8123/", "wake_port": "10400", "timezone": "America/New_York", "docmost_mcp_url": ""})
    assert not e and c["ha_url"] == "http://ha.local:8123" and c["wake_port"] == 10400 and c["docmost_mcp_url"] == ""


def test_env_secret_rules():
    _, e = core.validate_env({"HA_TOKEN": "has space", "OTHER": "x"})
    assert set(e) == {"HA_TOKEN", "OTHER"}


def test_apply_writes_private_files_with_backup_and_keeps_other_keys():
    reset()
    json.dump({"region": "VA", "places": {"x": "y"}}, open(core.household_path(), "w"))
    open(core.env_path(), "w").write("# flags\nRESPONDER=1\nHA_TOKEN=old\n")
    r = core.apply({"ha_url": "http://ha:8123", "region": "VA"}, {"HA_TOKEN": "newtoken", "HERMES_API_KEY": "k1"})
    assert r["ok"] and r["restart_needed"] and len(r["backups"]) == 2
    h = json.load(open(core.household_path()))
    assert h["ha_url"] == "http://ha:8123" and h["places"] == {"x": "y"}                         # untouched keys survive
    env = open(core.env_path()).read()
    assert "RESPONDER=1" in env and "# flags" in env and "HA_TOKEN=newtoken" in env and "HERMES_API_KEY=k1" in env and "old" not in env
    for p in (core.household_path(), core.env_path(), *r["backups"]):
        assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert any("old" in open(b).read() for b in r["backups"] if b.startswith(core.env_path()))
    assert "newtoken" not in json.dumps(r)                                                        # secrets never echoed


def test_no_change_writes_nothing_and_blank_secret_keeps_value():
    reset()
    core.apply({"ha_url": "http://ha:8123"}, {"HA_TOKEN": "t1"})
    before = os.listdir(D)
    r = core.apply({"ha_url": "http://ha:8123"}, {"HA_TOKEN": ""})
    assert r["ok"] and not r["written"] and os.listdir(D) == before
    assert core.state()["secrets"]["HA_TOKEN"]["set"] and "t1" not in json.dumps(core.state())


def test_invalid_input_writes_nothing():
    reset()
    r = core.apply({"ha_url": "nope"}, {})
    assert not r["ok"] and not os.path.exists(core.household_path())


def _app():
    app = web.Application(middlewares=[auth.middleware])
    auth.add_routes(app)
    sweb.add_routes(app)
    return app


async def _login_as(c, name, role):
    users = auth.load_users()
    users[name] = {"hash": auth.hash_password(PW), "role": role}
    auth.save_users(users)
    r = await c.post("/api/auth/login", json={"username": name, "password": PW}, headers=H)
    assert r.status == 200


def test_routes_admin_only_and_roundtrip():
    reset()
    async def go():
        async with TestClient(TestServer(_app())) as c:
            r = await c.get("/setup", allow_redirects=False)
            assert r.status == 302 and r.headers["Location"] == "/login"                           # anonymous page -> login
            assert (await c.get("/api/setup/state")).status == 401
            await _login_as(c, "bob", "user")
            assert (await c.get("/api/setup/state")).status == 403
            assert (await c.get("/setup")).status == 403
            await _login_as(c, "amy", "admin")
            st = await (await c.get("/api/setup/state")).json()
            assert st["values"]["timezone"] and not st["secrets"]["HA_TOKEN"]["set"]
            r = await c.post("/api/setup/preview", json={"values": {"ha_url": "bad"}}, headers=H)
            assert r.status == 400
            r = await c.post("/api/setup/apply", json={"values": {"ha_url": "http://ha:8123"}, "env": {"HA_TOKEN": "tok"}}, headers=H)
            assert r.status == 200 and (await r.json())["restart_needed"]
            assert (await c.post("/api/setup/apply", json={"values": {}}, headers={})).status == 403   # CSRF header required
            r = await c.post("/api/setup/probe", json={"probe": "wake", "values": {"wake_host": "127.0.0.1", "wake_port": 1}}, headers=H)
            assert (await r.json())["ok"] is False
    asyncio.run(go())


# ---------------------------------------------------------------- phase 2: home keys and discovery
from setup_wizard import discover, home                                         # noqa: E402


def test_home_validation_accepts_real_shapes_and_rejects_bad():
    ok = {"calendars": ["calendar.a", "calendar.b"], "weather_entity": "weather.home", "forecast_today_sensor": "sensor.x_today_forecast",
          "kiosk_targets": {"kitchen": "sensor.k_browser_path"}, "agenda_hold_s": "90", "phone_notify_service": "mobile_app_pixel",
          "places": {"Beer Garden": "Beer Garden, Town"}, "stt_vocabulary": ["Nina", "Takoda"],
          "routines": {"morning": {"script": "script.good_morning", "report": ["weather", "calendar"]}, "night": {"turn_off": ["light.a", "media_player.tv"]}},
          "schedule": {"calendars": {"Family": "calendar.fam"}, "labels": {"calendar.fam": "the family calendar"}, "speaker_calendars": {"amy": "calendar.a"}, "default_calendar": "family"}}
    c, e = core.validate(ok)
    assert not e and c["agenda_hold_s"] == 90 and c["schedule"]["calendars"] == {"family": "calendar.fam"}
    bad = {"calendars": ["light.x"], "weather_entity": "sensor.x", "agenda_hold_s": 1, "phone_notify_service": "notify.all",
           "routines": {"lunch": {}}, "schedule": {"default_calendar": "nope"}, "kiosk_targets": {"k": "light.x"}}
    _, e = core.validate(bad)
    assert set(e) == set(bad)
    _, e = core.validate({"routines": {"morning": {"script": "script.a", "turn_on": ["light.a"]}}})
    assert "routines" in e                                                       # script XOR device lists
    _, e = core.validate({"routines": {"morning": {"turn_on": ["lock.front_door"]}}})
    assert "routines" in e                                                       # only light/switch/media_player may be switched by a routine


def test_apply_home_keys_preserves_hand_edited_extras():
    reset()
    json.dump({"routines": {"morning": {"script": "script.old", "custom_flag": True}}, "schedule": {"calendars": {"a": "calendar.a"}, "future_field": 1}},
              open(core.household_path(), "w"))
    r = core.apply({"routines": {"morning": {"script": "script.new"}}, "schedule": {"calendars": {"b": "calendar.b"}}}, {})
    assert r["ok"]
    h = json.load(open(core.household_path()))
    assert h["routines"]["morning"] == {"script": "script.new", "custom_flag": True}
    assert h["schedule"] == {"calendars": {"b": "calendar.b"}, "future_field": 1}


def test_round_trip_of_unchanged_values_is_not_a_change():
    reset()
    core.apply({"calendars": ["calendar.a"], "routines": {"night": {"turn_off": ["light.a"]}}}, {})
    p = core.plan(core.effective(), {})
    assert not p["errors"] and not p["changes"]


def test_discover_summarize_returns_ids_and_names_only():
    states = [{"entity_id": "calendar.fam", "state": "on", "attributes": {"friendly_name": "Family", "message": "private event title"}},
              {"entity_id": "weather.home", "attributes": {}}, {"entity_id": "sensor.nws_today_forecast", "attributes": {}},
              {"entity_id": "sensor.kitchen_browser_path", "attributes": {}}, {"entity_id": "script.good_morning", "attributes": {}},
              {"entity_id": "light.lamp", "attributes": {"friendly_name": "Lamp"}}, {"entity_id": "lock.front", "attributes": {}}]
    services = [{"domain": "notify", "services": {"mobile_app_pixel": {}, "notify": {}}}]
    d = discover.summarize(states, services)
    assert d["calendars"] == [{"id": "calendar.fam", "name": "Family"}] and d["phones"] == ["mobile_app_pixel"]
    assert [x["id"] for x in d["devices"]] == ["light.lamp"] and d["browser_paths"][0]["id"] == "sensor.kitchen_browser_path"
    assert "private event title" not in json.dumps(d)


def test_discover_route_against_fake_ha():
    reset()
    async def go():
        ha = web.Application()
        async def states(r):
            return web.json_response([{"entity_id": "calendar.fam", "attributes": {"friendly_name": "Family"}}]) if r.headers.get("Authorization") == "Bearer good" else web.Response(status=401)
        async def services(r): return web.json_response([])
        ha.router.add_get("/api/states", states)
        ha.router.add_get("/api/services", services)
        async with TestClient(TestServer(ha)) as hac, TestClient(TestServer(_app())) as c:
            await _login_as(c, "amy", "admin")
            url = str(hac.make_url("")).rstrip("/")
            r = await c.post("/api/setup/discover", json={"values": {"ha_url": url}, "env": {"HA_TOKEN": "good"}}, headers=H)
            assert r.status == 200 and (await r.json())["calendars"][0]["id"] == "calendar.fam"
            r = await c.post("/api/setup/discover", json={"values": {"ha_url": url}, "env": {"HA_TOKEN": "bad"}}, headers=H)
            assert r.status == 502 and "401" in (await r.json())["error"]
            r = await c.post("/api/setup/discover", json={"values": {"ha_url": url}, "env": {}}, headers=H)
            assert r.status == 400
    asyncio.run(go())


# ---------------------------------------------------------------- phase 3: runtime flags and the system check
from setup_wizard import doctor, flags                                            # noqa: E402


def test_flag_validation():
    c, e = flags.validate_flags({"TTS": "piper", "WAKE": "off", "KOKORO_SPEED": "1.25", "TIMEOUT": "30", "RESPONDER": "1", "STT_MODEL": ""})
    assert not e and c == {"TTS": "piper", "WAKE": "off", "KOKORO_SPEED": "1.25", "TIMEOUT": "30", "RESPONDER": "1"}
    _, e = flags.validate_flags({"TTS": "espeak", "WAKE": "computer", "KOKORO_SPEED": "9", "TIMEOUT": "1", "SENS": "x", "PORT": "1", "HA_TOKEN": "t"})
    assert set(e) == {"TTS", "WAKE", "KOKORO_SPEED", "TIMEOUT", "SENS", "PORT", "HA_TOKEN"}


def test_flags_written_to_env_preserving_other_lines():
    reset()
    open(core.env_path(), "w").write("# keep me\nKIOSK_PORT=8770\nRESPONDER=0\n")
    r = core.apply({}, {"RESPONDER": "1", "WAKE": "hey_jarvis", "TTS": ""})
    assert r["ok"]
    env = open(core.env_path()).read()
    assert "# keep me" in env and "KIOSK_PORT=8770" in env and "RESPONDER=1" in env and "RESPONDER=0" not in env and "WAKE=hey_jarvis" in env
    assert core.state()["flags"]["WAKE"] == "hey_jarvis" and core.state()["flags"]["TTS"] == ""
    assert not core.apply({}, {"TTS": "bogus"})["ok"]


def test_doctor_reports_and_never_mutates(monkeypatch):
    reset()
    before = sorted(os.listdir(D))
    async def go():
        import aiohttp
        async with aiohttp.ClientSession() as s:
            return await doctor.run_all(s)
    d = asyncio.run(go())
    ids = {c["id"]: c for c in d["checks"]}
    assert set(ids) >= {"cert", "voice", "admin", "perms", "config", "service", "speaker", "llama", "wake"}
    assert ids["config"]["status"] == "warn" and "household.json" in ids["config"]["detail"]
    assert d["overall"] in ("warn", "fail")
    assert sorted(os.listdir(D)) == before                                              # read-only
    assert all(c["fix"] is None or isinstance(c["fix"], str) for c in d["checks"])


def test_perms_check_flags_world_readable_env():
    reset()
    open(core.env_path(), "w").write("A=1\n")
    os.chmod(core.env_path(), 0o644)
    c = doctor.check_files()
    assert c["status"] == "warn" and c["fix"].startswith("chmod 600")
    os.chmod(core.env_path(), 0o600)
    assert doctor.check_files()["status"] == "ok"


def test_doctor_route_admin_only():
    reset()
    async def go():
        async with TestClient(TestServer(_app())) as c:
            assert (await c.get("/api/setup/doctor")).status == 401
            await _login_as(c, "bob", "user")
            assert (await c.get("/api/setup/doctor")).status == 403
            await _login_as(c, "amy", "admin")
            r = await c.get("/api/setup/doctor")
            assert r.status == 200 and "checks" in await r.json()
    asyncio.run(go())


def test_speakers_status_is_read_only_and_admin_only(tmp_path, monkeypatch):
    reset()
    monkeypatch.setenv("SPEAKER_DIR", str(tmp_path / "sp"))
    import importlib
    from speaker_id import store
    monkeypatch.setattr(store, "ROOT", str(tmp_path / "sp"))
    store.init()
    open(os.path.join(store.ROOT, "profiles", "amy.json"), "w").write(json.dumps(
        {"speaker_id": "amy", "display_name": "Amy", "role": "adult", "enrollment_samples": 7}))
    async def go():
        async with TestClient(TestServer(_app())) as c:
            assert (await c.get("/api/setup/speakers")).status == 401
            await _login_as(c, "bob", "user")
            assert (await c.get("/api/setup/speakers")).status == 403
            await _login_as(c, "amy", "admin")
            r = await c.get("/api/setup/speakers")
            j = await r.json()
            assert r.status == 200 and j["profiles"] == [{"id": "amy", "name": "Amy", "role": "adult", "samples": 7}]
            assert set(j) == {"enabled", "python_ok", "python", "profiles", "pending", "audio_dir"}
    asyncio.run(go())
