"""Routing, tool choice, graceful degradation and the visual journal (no network, no model). Author: Claude (Claude Code on AI1)."""
import datetime as dt
import os
import sqlite3
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
import household  # noqa: E402
import frigate_vision as fv  # noqa: E402
import visual_journal as vj  # noqa: E402

CAMS = ["Front_Door", "Driveway_Cam", "Rear_Dome", "Garage"]
household._DATA.update({"frigate_aliases": {"porch": "Front_Door", "driveway": "Driveway_Cam", "backyard": "Rear_Dome"},
                        "frigate_outdoor": ["Front_Door", "Driveway_Cam", "Rear_Dome"], "frigate_hidden": ["Bedroom"]})
fv.list_cameras = lambda: list(CAMS)


def setup_module_env():
    os.environ["NINA_FRIGATE_VISION_URL"] = "http://model.invalid"
    os.environ["NINA_FRIGATE_URL"] = "http://frigate.invalid"
    fv._alias_cache.update(t=0.0, m={})


setup_module_env()


class Routing(unittest.TestCase):
    def setUp(self):
        setup_module_env()

    def test_off_without_endpoint(self):
        del os.environ["NINA_FRIGATE_VISION_URL"]
        try:
            self.assertEqual(fv.intent("what's happening in the driveway"), "")
        finally:
            setup_module_env()

    def test_claims_camera_questions(self):
        for q in ("Nina, what's happening in the driveway?", "Has Rex been outside in the last hour?", "Did someone leave a package at the porch?",
                  "What happened before the driveway motion alert?", "Is the garage door open?", "What happened in the rear dome this afternoon?",
                  "Summarize the recent porch events.", "When was the last time a dog was outside?", "How many times did a car pull in today?",
                  "Has a dog been outside in the last hour?", "Have any cars pulled into the driveway today?", "Did anyone come to the porch today?"):
            self.assertTrue(fv.intent(q), q)

    def test_leaves_other_requests_alone(self):
        for q in ("open the garage door", "turn off the backyard lights", "what's the weather in the backyard", "what's on my calendar today", "what is the capital of France",
                  "when was my last appointment", "set a timer for ten minutes", "what time did the meeting start"):
            self.assertEqual(fv.intent(q), "", q)

    def test_hidden_camera_is_never_resolved(self):
        self.assertNotIn("bedroom", fv.aliases())
        self.assertEqual(fv.cameras_in("what is in the bedroom"), [])

    def test_ranges(self):
        now = dt.datetime(2026, 12, 5, 15, 0).timestamp()
        self.assertEqual(fv.parse_range("in the last hour", now), (now - 3600, now))
        a, b = fv.parse_range("this afternoon", now)
        self.assertEqual((dt.datetime.fromtimestamp(a).hour, b), (12, now))
        self.assertIsNone(fv.parse_range("what's happening in the driveway", now))

    def test_event_id_is_validated(self):
        with self.assertRaises(ValueError):
            fv.get_event_clip("../config")

    def test_labels(self):
        self.assertEqual(fv.labels_in("did a car or a dog come by"), ["car", "dog"])


class ToolChoice(unittest.TestCase):
    NOW = dt.datetime(2026, 12, 5, 15, 0).timestamp()

    def pick(self, q):
        return fv.choose_tool(q, self.NOW)["tool"]

    def test_present_tense_uses_a_snapshot(self):
        self.assertEqual(self.pick("what's happening in the driveway"), "analyze_camera_image")
        self.assertEqual(self.pick("is the garage door open"), "analyze_camera_image")

    def test_sequence_questions_use_one_event_clip(self):
        self.assertEqual(self.pick("did someone leave a package at the porch in the last hour"), "analyze_camera_video")
        self.assertEqual(self.pick("what happened before the driveway alert earlier"), "analyze_camera_video")

    def test_summaries_and_animals_use_history(self):
        self.assertEqual(self.pick("summarize the recent porch events"), "query_camera_history")
        self.assertEqual(fv.choose_tool("has Rex been outside in the last hour", self.NOW)["cameras"], fv.outdoor())

    def test_cars_and_animals_default_to_outdoor_cameras(self):
        self.assertEqual(fv.choose_tool("when was the last time a car came by", self.NOW)["cameras"], fv.outdoor())
        self.assertEqual(fv.choose_tool("has a dog been out in the last hour", self.NOW)["cameras"], fv.outdoor())

    def test_unknown_place_asks(self):
        self.assertEqual(self.pick("what happened earlier"), "ask_which_camera")

    def test_schemas_match_the_function_names(self):
        for t in fv.TOOL_SCHEMAS:
            self.assertTrue(callable(getattr(fv, t["function"]["name"])), t["function"]["name"])


class Degradation(unittest.TestCase):
    """Nina must stay up and say something useful when the camera system or the model fails."""
    def setUp(self):
        setup_module_env(); fv._breaker.update(fails=0, until=0.0)

    def test_camera_system_down_is_spoken(self):
        def boom(*a, **k): raise fv.VisionUnavailable("I can't reach the camera system right now.")
        orig = fv.get_camera_snapshot; fv.get_camera_snapshot = boom
        try:
            self.assertIn("can't reach", fv.answer("what's happening in the driveway"))
        finally:
            fv.get_camera_snapshot = orig

    def test_unexpected_exception_never_escapes(self):
        orig = fv.analyze_camera_image
        fv.analyze_camera_image = lambda *a, **k: 1 / 0
        try:
            self.assertIn("problem", fv.answer("what's happening in the driveway"))
        finally:
            fv.analyze_camera_image = orig

    def test_breaker_fails_fast_after_repeated_model_failures(self):
        calls = []
        orig = fv._http
        fv._http = lambda *a, **k: calls.append(1) or (_ for _ in ()).throw(ConnectionError("down"))
        try:
            for _ in range(fv.BREAKER_FAILS):
                with self.assertRaises(fv.VisionUnavailable):
                    fv.ask_model([{"type": "text", "text": "x"}])
            n = len(calls)
            with self.assertRaises(fv.VisionUnavailable):
                fv.ask_model([{"type": "text", "text": "x"}])
            self.assertEqual(len(calls), n)            # no further request while the breaker is open
        finally:
            fv._http = orig; fv._breaker.update(fails=0, until=0.0)


class LongEvents(unittest.TestCase):
    """A parked car is one event for hours: only its first minute may be fetched."""
    def setUp(self):
        setup_module_env(); fv._breaker.update(fails=0, until=0.0)

    def test_only_the_start_of_a_long_event_is_fetched(self):
        now = time.time(); seen = {}
        ev = {"id": "x", "camera": "Driveway_Cam", "label": "car", "start_time": now - 7200, "end_time": now - 60, "has_clip": True, "zones": []}
        o = (fv.find_camera_events, fv.get_recording, fv.video_content, fv.ask_model)
        fv.find_camera_events = lambda *a, **k: [ev]
        fv.get_recording = lambda cam, a, b: seen.update(span=b - a) or b"mp4"
        fv.video_content = lambda mp4, mode="native", frames=12, max_s=None: (seen.update(mode=mode) or [], 0)
        fv.ask_model = lambda *a, **k: ("a car is parked", {})
        try:
            self.assertEqual(fv.analyze_latest_event("Driveway_Cam", (now - 86400, now), "what happened before the alert", ["car"]), "a car is parked")
        finally:
            fv.find_camera_events, fv.get_recording, fv.video_content, fv.ask_model = o
        self.assertLessEqual(seen["span"], fv.FRAMES_WINDOW_S + 4); self.assertEqual(seen["mode"], "frames")


class Journal(unittest.TestCase):
    def setUp(self):
        setup_module_env()
        self.tmp = tempfile.mkdtemp(); vj.DB = os.path.join(self.tmp, "j.sqlite3"); self.db = vj.connect()

    def ev(self, i, cam="Driveway_Cam", label="car", ago=3600, dur=20):
        t = time.time() - ago
        return {"id": f"e{i}", "camera": cam, "label": label, "start_time": t, "end_time": t + dur}

    def test_add_search_and_links(self):
        vj.add_entry(self.db, self.ev(1), "a dark car pulls into the driveway and stops near the garage")
        vj.add_entry(self.db, self.ev(2, "Rear_Dome", "dog", 7200), "a brown dog runs across the lawn")
        r = vj.search(self.db, "dog lawn")
        self.assertEqual([x["frigate_id"] for x in r], ["e2"]); self.assertTrue(r[0]["clip_url"].endswith("/api/events/e2/clip.mp4"))
        self.assertEqual(len(vj.search(self.db, "", label="car")), 1)
        self.assertFalse(vj.add_entry(self.db, self.ev(1), "duplicate"))           # same Frigate event is stored once

    def test_answer_is_speakable_and_hedged(self):
        vj.add_entry(self.db, self.ev(1), "a dark car pulls into the driveway")
        a = vj.answer("when was the last time a car came by", label="car")
        self.assertIn("driveway cam camera", a); self.assertIn("could be wrong", a.replace("can be wrong", "could be wrong"))
        self.assertEqual(vj.answer("when was the last time a unicorn came by", label="cat"), "")
        self.assertIn("1 matching detection", vj.answer("how many times did a car come by today", label="car", since=time.time() - 86400))

    def test_database_is_private(self):
        self.assertEqual(oct(os.stat(vj.DB).st_mode & 0o777), "0o600")

    def test_off_without_journal_cameras(self):
        household._DATA["frigate_journal_cameras"] = []
        self.assertEqual(vj.poll(self.db), 0)


if __name__ == "__main__":
    unittest.main()
