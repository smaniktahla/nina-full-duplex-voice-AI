"""Regression coverage for Nina's dashboard-only acknowledgments."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
import tools  # noqa: E402


def test_confirm_display_only_requests():
    result = {"topic": "uptime", "name": "Uptime Kuma", "visible": True}
    expected = "The Uptime Kuma dashboard is on this screen."
    assert tools.dashboard_reply("Uptime", result) == expected
    assert tools.dashboard_reply("Hey Nina, can you show me server uptime?", result) == expected
    assert tools.dashboard_reply("Show me uptime and turn off the lights", result) == ""


def test_keep_forecast_and_scope_acknowledgment_to_verified_path():
    result = {"topic": "weather", "name": "Weather", "visible": False}
    assert tools.dashboard_reply("What's the weather today?", result) == ""
    assert "couldn't confirm" in tools.dashboard_reply("Show me the weather dashboard", result)
    assert tools.dashboard_reply("Show me the swimming pool", None) == ""
    result = {"topic": "swimming pool", "name": "Pool", "visible": True}
    assert tools.dashboard_reply("Show me the swimming pool", result) == "The Pool dashboard is on this screen."
