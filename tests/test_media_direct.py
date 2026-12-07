"""The media skill must not depend on the tick model's speak/silent gate: a finished media question is started by code (like routine / team / schedule)."""
import json, os, re, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
import tools                                                                   # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def configured(monkeypatch, tmp_path, on=True):
    p = tmp_path / "media.json"
    if on:
        p.write_text(json.dumps({"seerr": {"url": "http://example.invalid", "key": "k"}}))
    elif p.exists():
        p.unlink()
    monkeypatch.setattr(tools, "MEDIA_CONFIG", str(p))


def test_media_questions_are_owned_only_when_configured(monkeypatch, tmp_path):
    for q in ("is anything stalled", "what's the status of our requests", "is Example Movie in plex yet", "what's downloading"):
        configured(monkeypatch, tmp_path, on=True)
        assert tools.media_owns(q), q
        configured(monkeypatch, tmp_path, on=False)
        assert not tools.media_owns(q), q


def test_ordinary_requests_are_not_owned(monkeypatch, tmp_path):
    configured(monkeypatch, tmp_path, on=True)
    for q in ("what time is it", "turn on the lights", "flip a coin", "what's the weather tomorrow", "show me the route", "good morning"):
        assert not tools.media_owns(q), q


def test_server_starts_media_before_the_tick_model_decides():
    src = open(os.path.join(HERE, "..", "live", "server.py")).read()
    hook = src.index("tools_mod.media_owns(self.user_buf)")
    assert hook < src.index("r = await self.call_llm(prompt, False)"), "the media hand-off must come before the tick model call"
    assert 'self.start_tool("media", said)' in src[hook:hook + 900]
