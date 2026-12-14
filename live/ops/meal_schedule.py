#!/usr/bin/env python3
"""Run by two systemd timers (not the live voice process): the afternoon dinner suggestion and the evening
follow-up. Both are plain HTTP clients - of Tandoor directly, and of this same host's OWN running Nina
server (https://127.0.0.1:8443/api/proactive/*, live/proactive.py) using the proactive service token every
other "trusted script" (e.g. Home Assistant) already uses. Neither subcommand touches the live conversation
loop or needs it to import anything from this script.

    meal_schedule.py suggest   - afternoon: pick a recipe (meal_ops.suggest), speak it once, record it as
                                  today's suggestion (meal_ops.record_suggestion).
    meal_schedule.py followup  - evening: if today's suggestion hasn't been asked about yet, ask a short
                                  chain of fixed-answer questions and write ONE Tandoor cook-log entry.

Idempotent against a timer firing twice: `suggest` does nothing once a suggestion is already recorded for
today; `followup` does nothing once today's suggestion is marked followed_up. Every /api/proactive/ask call
also carries a stable idempotency id, so a retried step replays its first outcome instead of asking twice.

Config (household.json): tandoor_url, tandoor_token (see live/tandoor.py), meal_kiosk_endpoint (the
proactive endpoint id to target - the screen id the kiosk declares, or its NINA_ENDPOINT_NAMES alias;
see live/proactive.py). NINA_SELF_URL overrides the local server's own base URL (default
https://127.0.0.1:8443) for a non-default PORT.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # live/ itself, for household/tandoor/meal_ops

import aiohttp

import household
import meal_ops
import tandoor
from auth import proactive_token

SELF_URL = os.environ.get("NINA_SELF_URL", "https://127.0.0.1:8443")
TARGET = household.get("meal_kiosk_endpoint") or "all"


def _local_session():
    """A session for this host's own Nina server: its cert is self-signed (gen_cert.sh), fine for a loopback call."""
    return aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False))


async def _proactive(http, path: str, body: dict) -> dict:
    headers = {"X-Nina-Service": proactive_token()}
    async with http.post(SELF_URL + path, json=body, headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as r:
        return await r.json()


async def announce(http, message: str, iid: str) -> dict:
    return await _proactive(http, "/api/proactive/announce", {"message": message, "target": TARGET, "priority": "routine", "id": iid})


async def ask(http, question: str, answers: list[dict], iid: str, timeout: float = 20.0) -> dict:
    return await _proactive(http, "/api/proactive/ask", {"question": question, "answers": answers, "target": TARGET,
                                                          "priority": "routine", "timeout": timeout, "id": iid})


def _answers(*pairs):
    """pairs: (id, sentence[, reply]). Keeps the ask() payload shape in one place instead of repeating it."""
    return [{"id": a[0], "sentences": [a[1]], **({"reply": a[2]} if len(a) > 2 else {})} for a in pairs]


async def do_suggest() -> None:
    state = meal_ops.load_state()
    today = dt.date.today().isoformat()
    if state.get("date") == today:
        print("already suggested today (%s): %s" % (today, state.get("name")))
        return
    async with aiohttp.ClientSession() as http:
        picked = await meal_ops.suggest(http)
        if picked is None:
            print("no eligible (dinner-tagged) recipes in Tandoor; nothing to suggest")
            return
        async with _local_session() as local:
            await announce(local, picked["speech"], "meal-suggest-%s" % today)
    meal_ops.record_suggestion(picked["recipe"])
    print("suggested: %s" % picked["recipe"]["name"])


async def do_followup() -> None:
    state = meal_ops.load_state()
    today = dt.date.today().isoformat()
    if state.get("date") != today or state.get("followed_up"):
        print("nothing to follow up on")
        return
    name, recipe_id = state["name"], state["recipe_id"]

    def mark_done():
        state["followed_up"] = True
        meal_ops.save_state(state)

    async with _local_session() as local:
        cooked = await ask(local, "Did you end up cooking %s tonight?" % name,
                           _answers(("yes", "yes", "Great!"), ("no", "no", "Okay, no worries.")),
                           "meal-followup-cooked-%s" % today)
        if cooked["status"] != "answered":
            print("follow-up: no answer (%s), not asking again today" % cooked["status"])
            mark_done()
            return
        if cooked["answer_id"] != "yes":
            print("not cooked; skipping")
            mark_done()
            return

        liked = await ask(local, "Did you like it?",
                          _answers(("loved", "loved it", "Glad to hear it."), ("fine", "it was fine"),
                                   ("not_really", "not really")), "meal-followup-liked-%s" % today)
        kids = await ask(local, "Did the kids like it?",
                         _answers(("yes", "yes"), ("no", "no"), ("skip", "they didn't try it")),
                         "meal-followup-kids-%s" % today)
        difficulty = await ask(local, "How easy was it to make?",
                               _answers(("easy", "easy"), ("medium", "medium"), ("hard", "hard")),
                               "meal-followup-difficulty-%s" % today)
        repeat = await ask(local, "Want to make it again sometime?",
                           _answers(("yes", "yes"), ("no", "no"), ("maybe", "maybe")),
                           "meal-followup-repeat-%s" % today)

    rating = meal_ops.ANSWER_RATING.get(liked.get("answer_id"))
    comment_bits = []
    if kids.get("status") == "answered" and kids["answer_id"] != "skip":
        comment_bits.append("kids:%s" % kids["answer_id"])
    if difficulty.get("status") == "answered":
        comment_bits.append("difficulty:%s" % difficulty["answer_id"])
    if repeat.get("status") == "answered":
        comment_bits.append("repeat:%s" % repeat["answer_id"])
    comment = " ".join(comment_bits)

    async with aiohttp.ClientSession() as http:
        try:
            await tandoor.create_cook_log(http, recipe_id, rating, comment)
            print("logged: %s rating=%s comment=%r" % (name, rating, comment))
        except tandoor.TandoorError as e:
            print("Tandoor write failed, not marking followed-up so tonight's timer can retry: %s" % e)
            return
    mark_done()


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("suggest", "followup"):
        print(__doc__)
        sys.exit(2)
    asyncio.run(do_suggest() if sys.argv[1] == "suggest" else do_followup())


if __name__ == "__main__":
    main()
