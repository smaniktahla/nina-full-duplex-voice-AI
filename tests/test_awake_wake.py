"""The wake phrase while already awake: bare greeting, greeting plus command, and ordinary speech that must not be taken."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
import awake_wake                                                              # noqa: E402
from wake import PHRASE_WAKE, WAKE_TOKENS                                      # noqa: E402

RX = PHRASE_WAKE["hey_nina"]


def c(t): return awake_wake.classify(t, RX, WAKE_TOKENS)


def test_bare_greeting_in_any_whisper_spelling():
    for t in ("Hey Nina", "Hey Nina.", "hey nina!", "Hey, Nina", "Okay Nina", "hi neena", "Hey Nia", "hay ninna"):
        assert c(t) == "bare", t


def test_greeting_with_a_request_is_a_command():
    for t in ("Hey Nina, what's the weather", "Hey Nina is anything stalled", "okay nina turn on the lights"):
        assert c(t) == "command", t


def test_ordinary_speech_and_near_misses_are_not_wake_phrases():
    for t in ("", "   ", "what's the weather", "Nina is nice", "I told Nina hey", "Hey Dina", "hey nine", "then hey nina said"):
        assert c(t) == "", t


def test_uses_the_servers_own_regex_so_both_paths_agree():
    import re
    assert all(re.search(RX, t, re.I) for t in ("Hey Nina", "Okay Nina"))
