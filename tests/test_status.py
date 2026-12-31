"""Dashboard health summary: quiet when fine, specific when not."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
import status


def test_all_fine_is_ok():
    d = status.Disconnects()
    out = status.build({"cn60", "n5105"}, {"cn60", "n5105"}, {"n5105": True}, True, d, {})
    assert out["ok"] and out["problems"] == []


def test_each_failure_is_named():
    d = status.Disconnects()
    for _ in range(5):
        d.record("n5105", 20)
    out = status.build({"cn60", "n5105"}, {"n5105"}, {"n5105": False}, False, d, {})
    assert not out["ok"]
    text = " ".join(out["problems"])
    assert "cn60 voice client is not connected" in text and "n5105 voice connection keeps dropping" in text
    assert "n5105 camera has no fresh frame" in text and "vision model is not answering" in text


def test_old_disconnects_age_out():
    now = [1000.0]
    d = status.Disconnects(clock=lambda: now[0])
    d.record("a", 1)
    now[0] += 7200
    assert d.count("a") == 0
