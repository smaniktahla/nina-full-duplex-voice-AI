#!/usr/bin/env python3
"""Pure-logic checks for meal_ops.py: no Tandoor, no household.json, no network. Run directly: python3 meal_ops_test.py"""
import datetime as dt
import sys

import meal_ops as m


def _iso(days_ago):
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days_ago)).isoformat()


def test_owns():
    for t in ("what should I cook tonight", "hey nina what's for dinner", "suggest a recipe",
             "suggest something to make", "give me a recipe suggestion", "what should we make"):
        assert m.owns(t), t
    for t in ("what time is it", "what should I wear tonight", "turn on the kitchen lights"):
        assert not m.owns(t), t


def test_parse_comment():
    assert m.parse_comment("kids:yes difficulty:easy repeat:no") == {"kids": "yes", "difficulty": "easy", "repeat": "no"}
    assert m.parse_comment("") == {}
    assert m.parse_comment("just some free text with no structure") == {}


def test_history_for():
    logs = [{"recipe": 1, "rating": 4, "comment": "kids:yes difficulty:easy repeat:yes", "created_at": _iso(5)},
           {"recipe": 1, "rating": 2, "comment": "kids:no difficulty:hard repeat:maybe", "created_at": _iso(40)}]
    h = m.history_for(1, logs)
    assert h["rating"] == 4 and h["kids"] == "yes" and h["times_cooked"] == 2       # newest entry wins, but both count toward times_cooked
    assert m.history_for(999, logs) == {}


def test_rank_prefers_never_cooked_and_sinks_do_not_repeat():
    recipes = [{"id": 1, "name": "never cooked"}, {"id": 2, "name": "loved recent"}, {"id": 3, "name": "hated, do not repeat"}]
    logs = [{"recipe": 2, "rating": 5, "comment": "repeat:yes", "created_at": _iso(3)},
           {"recipe": 3, "rating": 1, "comment": "repeat:no", "created_at": _iso(90)}]
    ranked = [r["id"] for r, _ in m.rank(recipes, logs)]
    assert ranked[0] == 1, ranked                 # never-cooked always wins
    assert ranked[-1] == 3, ranked                 # explicit "don't make again" always sinks, even though it's the oldest


def test_rank_favours_stale_over_recent_when_both_have_history():
    recipes = [{"id": 1, "name": "cooked long ago"}, {"id": 2, "name": "cooked yesterday"}]
    logs = [{"recipe": 1, "rating": 4, "comment": "", "created_at": _iso(45)},
           {"recipe": 2, "rating": 4, "comment": "", "created_at": _iso(1)}]
    ranked = [r["id"] for r, _ in m.rank(recipes, logs)]
    assert ranked[0] == 1, ranked


def test_speech_for_never_cooked_and_with_history():
    assert m.speech_for({"id": 1, "name": "Tacos"}, {}) == "You haven't made Tacos before. Want to try it tonight?"
    speech = m.speech_for({"id": 1, "name": "Tacos"}, {"rating": 5, "kids": "yes", "difficulty": "easy", "days_ago": 10})
    assert speech.startswith("How about Tacos? You last made it 10 days ago.")
    assert "You rated it 5 out of 5" in speech and "the kids liked it" in speech and "it was easy to make" in speech


def test_state_roundtrip(tmp_path_str=None):
    import os
    import meal_ops
    path = (tmp_path_str or "/tmp") + "/meal_ops_test_state.json"
    old = meal_ops.STATE_PATH
    meal_ops.STATE_PATH = path
    try:
        assert meal_ops.load_state() == {}
        meal_ops.record_suggestion({"id": 42, "name": "Test Recipe"})
        state = meal_ops.load_state()
        assert state["recipe_id"] == 42 and state["name"] == "Test Recipe" and state["followed_up"] is False
    finally:
        meal_ops.STATE_PATH = old
        if os.path.exists(path):
            os.remove(path)


if __name__ == "__main__":
    fns = [v for k, v in list(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok:", fn.__name__)
    print("%d tests passed" % len(fns))
    sys.exit(0)
