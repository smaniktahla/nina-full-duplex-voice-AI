"""A finished weather question is started by code before the tick model decides (it dropped "What's the weather tomorrow?" as silence)."""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "live"))
import claims                                                                  # noqa: E402


def test_the_dropped_requests_are_weather_with_the_right_day():
    for text, day in (("What's the weather tomorrow?", "tomorrow"), ("Hey, what's the weather tomorrow?", "tomorrow"), ("Can you show me the weather today?", "today")):
        assert claims.claim(text, offered=False) == "weather", text
        assert claims.weather_when(text) == day, text


def test_other_requests_are_not_taken_by_the_weather_hand_off():
    for text in ("what time is it", "turn on the lights", "how long to get to the airport", "flip a coin", "Hey Nina"):
        assert claims.claim(text, offered=False) != "weather", text


def test_server_starts_weather_before_the_tick_model_decides():
    src = open(os.path.join(HERE, "..", "live", "server.py")).read()
    hook = src.index('== "weather"):')
    assert hook < src.index("r = await self.call_llm(prompt, False)"), "the weather hand-off must come before the tick model call"
    assert 'self.run_tool_call("weather", claims.weather_when(said))' in src[hook:hook + 900]
