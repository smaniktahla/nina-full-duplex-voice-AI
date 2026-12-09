"""Guards the safety shape of the reference blueprints (their behaviour is exercised in Home Assistant itself)."""
import os
import re

D = os.path.join(os.path.dirname(__file__), "..", "ha", "blueprints", "automation", "nina_proactive")


def read(name):
    with open(os.path.join(D, name)) as f:
        return f.read()


def test_actions_need_an_explicit_yes_and_ids_are_quoted():
    for name in ("bedtime.yaml", "valve_watchdog.yaml"):
        text = read(name)
        assert "get('answer_id') == 'yes'" in text and "get('status') == 'answered'" in text
        assert not re.search(r"id: (yes|no)\b", text)                      # YAML would turn these into booleans


def test_hard_limit_does_not_go_through_nina():
    limit = read("valve_watchdog.yaml").split("trigger.id in ['limit', 'restart']")[1].split("problem is defined")[0]
    assert "valve.close_valve" in limit and "nina_proactive" not in limit
