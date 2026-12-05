"""Regression coverage for Nina's dashboard-only acknowledgments."""
import asyncio
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
import claims  # noqa: E402
import tools  # noqa: E402
display_ops = claims.display_ops


def test_confirm_display_only_requests():
    result = {"topic": "uptime", "name": "Uptime Kuma", "visible": True}
    expected = "The Uptime Kuma dashboard is on this screen."
    assert tools.dashboard_reply("Uptime", result) == expected
    assert tools.dashboard_reply("Show me up time", result) == expected
    assert tools.dashboard_reply("Okay, can you show me up time?", result) == expected
    assert tools.dashboard_reply("How about uptime?", result) == expected
    assert tools.dashboard_reply("Hey Nina, can you show me server uptime?", result) == expected
    assert tools.dashboard_reply("Show me uptime and turn off the lights", result) == ""


def test_bare_server_outages_is_a_dashboard_request():
    result = {"topic": "outages", "name": "Uptime Kuma", "visible": True}
    assert tools.dashboard_reply("Server outages.", result) == "The Uptime Kuma dashboard is on this screen."
    assert tools.dashboard_reply("What causes server outages?", result) == ""


def test_keep_forecast_and_scope_acknowledgment_to_verified_path():
    result = {"topic": "weather", "name": "Weather", "visible": False}
    assert tools.dashboard_reply("What's the weather today?", result) == ""
    assert "couldn't confirm" in tools.dashboard_reply("Show me the weather dashboard", result)
    assert tools.dashboard_reply("Show me the swimming pool", None) == ""
    result = {"topic": "swimming pool", "name": "Pool", "visible": True}
    assert tools.dashboard_reply("Show me the swimming pool", result) == "The Pool dashboard is on this screen."

def test_agenda_uses_only_originating_browser(monkeypatch):
    calls = []
    primary = "primary"
    original = display_ops.DisplayConfig(targets={"kitchen": "sensor.primary_browser_path"})
    io = display_ops.DisplayIO(None, None, None, None, asyncio.sleep)

    async def state(http, entity):
        assert entity == "input_text.dashboard_manager_target_browser"
        return {"state": primary}

    class Response:
        ok = True

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    class Http:
        def post(self, url, *, json, **kwargs):
            calls.append((url, json))
            return Response()

    async def show_agenda(scoped_io, cfg, doc):
        sensor_name = cfg.default_target.replace("-", "_")
        assert cfg.targets == {cfg.default_target: f"sensor.{sensor_name}_browser_path"}
        assert await scoped_io.show_page(cfg.agenda_path, cfg.agenda_hold_s)
        return display_ops.ToolResult(display_ops.Status.SUCCESS, None, reason="agenda_shown")

    monkeypatch.setattr(tools, "_state", state)
    monkeypatch.setattr(tools, "_hdr", lambda: {})
    monkeypatch.setattr(tools, "display_env", lambda http: (None, io, original))
    monkeypatch.setattr(display_ops, "show_agenda", show_agenda)
    now = dt.datetime(2026, 12, 5, tzinfo=dt.timezone.utc)
    asyncio.run(tools.agenda_popup(Http(), [], [now.date()], "Today", now, "kiosk-a"))
    asyncio.run(tools.agenda_popup(Http(), [], [now.date()], "Today", now, primary))
    assert calls[0] == (tools.HA_URL + "/api/events/dashboard_manager_kiosk_voice_view", {
        "browser_id": "kiosk-a", "path": original.agenda_path, "seconds": tools.AGENDA_HOLD_S,
    })
    assert calls[1][0] == tools.HA_URL + "/api/services/script/turn_on"
    assert calls[1][1]["variables"]["target_browser"] == primary
    assert original.targets == {"kitchen": "sensor.primary_browser_path"}
