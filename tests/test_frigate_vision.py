"""Routing and time-range logic for live/frigate_vision.py (no network, no model). Author: Claude (Claude Code on AI1)."""
import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
import frigate_vision as fv  # noqa: E402


class Routing(unittest.TestCase):
    def setUp(self):
        os.environ["NINA_FRIGATE_VISION_URL"] = "http://unused"

    def test_off_without_endpoint(self):
        del os.environ["NINA_FRIGATE_VISION_URL"]
        self.assertEqual(fv.intent("what's happening in the driveway"), "")

    def test_claims_camera_questions(self):
        for q in ("Nina, what's happening in the driveway?", "Has Apollo been outside in the last hour?", "Did someone leave a package at the front door?",
                  "What happened before the driveway motion alert?", "Is the workshop door open?", "What happened in the backyard this afternoon?", "Summarize the recent front door events."):
            self.assertTrue(fv.intent(q), q)

    def test_leaves_other_requests_alone(self):
        for q in ("open the workshop door", "turn off the basement lights", "what's the weather in the backyard", "what's on my calendar today", "what is the capital of France"):
            self.assertEqual(fv.intent(q), "", q)

    def test_ranges(self):
        now = dt.datetime(2026, 12, 5, 15, 0).timestamp()
        self.assertEqual(fv.parse_range("in the last hour", now), (now - 3600, now))
        a, b = fv.parse_range("this afternoon", now)
        self.assertEqual((dt.datetime.fromtimestamp(a).hour, b), (12, now))
        self.assertIsNone(fv.parse_range("what's happening in the driveway", now))

    def test_event_id_is_validated(self):
        with self.assertRaises(ValueError):
            fv.get_event_clip("../config")


if __name__ == "__main__":
    unittest.main()
