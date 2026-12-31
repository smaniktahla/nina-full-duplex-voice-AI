"""Household pronunciation overrides for spoken names (synthetic names only)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
import household                                                               # noqa: E402
import tts_engine                                                              # noqa: E402


def test_names_are_respelled_as_whole_words(monkeypatch):
    monkeypatch.setitem(household._DATA, "pronunciations", {"Xavi": "zˈɑvi"})
    assert tts_engine.respell("Hi Xavi.") == "Hi [Xavi](/zˈɑvi/)."
    assert tts_engine.respell("xavi's car") == "[xavi](/zˈɑvi/)'s car"
    assert tts_engine.respell("Xavier is here") == "Xavier is here"


def test_nothing_changes_without_the_setting(monkeypatch):
    monkeypatch.setitem(household._DATA, "pronunciations", {})
    assert tts_engine.respell("Hi Xavi.") == "Hi Xavi."
