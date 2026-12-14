""""What should I cook?": suggest a dinner recipe from Tandoor, weighted by its own cook-log history, and
track today's suggestion so the evening follow-up (meal_schedule.py) knows what to ask about.

Deterministic, no model in the loop: which recipe gets suggested is decided entirely by data (never cooked,
or not cooked in a while, and not flagged "don't repeat"), picked with a seeded random tie-break so the same
household state does not always suggest the exact same recipe. The model may only relay the speech this
module already wrote - same convention as routines.py, media_ops, etc.

Cook-log entries Nina writes encode the extra signals Tandoor's own rating/comment fields do not have a
column for (kids' opinion, difficulty, willingness to repeat) as a small fixed "key:value" convention inside
the free-text `comment`, e.g. "kids:yes difficulty:easy repeat:yes". `parse_comment` reads it back; anything
written by a human through Tandoor's own UI that does not match the convention is just prose and is ignored
for scoring, never an error.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import random
import re

import household
import tandoor

STATE_PATH = os.path.expanduser(household.get("meal_state_path") or "~/.local/share/nina/meal_state.json")
NEVER_COOKED_BONUS = 1000          # always sorts ahead of anything with history
STALE_DAYS = 10                    # cooked longer ago than this is "fair game again"
ANSWER_RATING = {"loved": 5, "fine": 3, "not_really": 1}       # meal_schedule.py's "did you like it" answer -> a Tandoor cook-log rating

_PHRASE = re.compile(
    r"(?:(?:hey )?nina[, ]*)?(?:please )?"
    r"(?:what(?:'s| is| should i| should we) (?:for dinner|cook|make)(?: tonight)?"
    r"|suggest(?: a)? (?:recipe|dinner|something to (?:cook|make))"
    r"|(?:give|got) me a recipe(?: suggestion)?"
    r"|recipe suggestion)"
    r"[?.! ]*$"
)


def owns(text: str) -> bool:
    t = " ".join((text or "").lower().replace("’", "'").split())
    return bool(_PHRASE.fullmatch(t))


# --------------------------------------------------------------------------
# cook-log history
# --------------------------------------------------------------------------

def parse_comment(comment: str) -> dict:
    """Read back Nina's own 'key:value key:value' convention; unrecognised text is simply not there."""
    out: dict = {}
    for m in re.finditer(r"\b(kids|difficulty|repeat):(\w+)", comment or "", re.I):
        out[m.group(1).lower()] = m.group(2).lower()
    return out


def _days_ago(iso: str) -> float:
    try:
        when = dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return STALE_DAYS + 1
    now = dt.datetime.now(when.tzinfo or dt.timezone.utc)
    return (now - when).total_seconds() / 86400


def history_for(recipe_id: int, logs: list[dict]) -> dict:
    """The most recent cook-log entry for this recipe (if any), with its structured fields parsed out."""
    rows = [r for r in logs if r.get("recipe") == recipe_id]
    if not rows:
        return {}
    latest = rows[0]                              # cook_logs() already sorts newest-first
    extra = parse_comment(latest.get("comment") or "")
    return {"rating": latest.get("rating"), "days_ago": _days_ago(latest.get("created_at") or ""),
            "times_cooked": len(rows), **extra}


def score(recipe: dict, hist: dict) -> float:
    """Higher = suggest sooner. Never-cooked wins outright; a flat "don't repeat" sinks it; otherwise
    favour what hasn't been made in a while, nudged up by a good rating and down by a poor one."""
    if not hist:
        return NEVER_COOKED_BONUS + random.random()
    if hist.get("repeat") == "no":
        return -100 + random.random()
    rating = hist.get("rating")
    rating_adj = (rating - 3) if isinstance(rating, int) else 0
    return min(hist.get("days_ago", 0), STALE_DAYS * 3) + rating_adj + random.random()


def rank(recipes: list[dict], logs: list[dict]) -> list[tuple[dict, dict]]:
    """[(recipe, history)], best suggestion first."""
    scored = [(r, history_for(r["id"], logs)) for r in recipes]
    scored.sort(key=lambda pair: score(*pair), reverse=True)
    return scored


def speech_for(recipe: dict, hist: dict) -> str:
    name = recipe["name"]
    if not hist:
        return "You haven't made %s before. Want to try it tonight?" % name
    bits = []
    if isinstance(hist.get("rating"), int):
        bits.append("you rated it %d out of 5" % hist["rating"])
    if hist.get("kids") == "yes":
        bits.append("the kids liked it")
    elif hist.get("kids") == "no":
        bits.append("the kids weren't into it last time")
    if hist.get("difficulty"):
        bits.append("it was %s to make" % hist["difficulty"])
    when = "a while ago" if hist["days_ago"] > 60 else "%d days ago" % round(hist["days_ago"])
    joined = ", and ".join(bits)
    detail = (" " + joined[:1].upper() + joined[1:] + ".") if bits else ""
    return "How about %s? You last made it %s.%s" % (name, when, detail)


# --------------------------------------------------------------------------
# state: today's suggestion, so the evening follow-up knows what to ask about
# --------------------------------------------------------------------------

def load_state() -> dict:
    try:
        return json.load(open(STATE_PATH))
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_PATH)


def record_suggestion(recipe: dict, now: dt.datetime | None = None) -> None:
    now = now or dt.datetime.now()
    save_state({"date": now.date().isoformat(), "recipe_id": recipe["id"], "name": recipe["name"],
               "suggested_at": now.isoformat(), "followed_up": False})


# --------------------------------------------------------------------------
# orchestration
# --------------------------------------------------------------------------

async def _dinner_recipes(http) -> list[dict]:
    kw = await tandoor.keyword_id(http, household.get("tandoor_dinner_keyword"))
    if kw is None:
        return []
    return await tandoor.recipes_by_keyword(http, kw)


async def suggest(http) -> dict | None:
    """-> {"recipe": {...}, "history": {...}, "speech": "..."}; None if Tandoor has no eligible recipes."""
    recipes = await _dinner_recipes(http)
    if not recipes:
        return None
    logs = await tandoor.cook_logs(http)
    recipe, hist = rank(recipes, logs)[0]
    return {"recipe": recipe, "history": hist, "speech": speech_for(recipe, hist)}


async def request(http, text: str) -> str:            # noqa: ARG001 - text is only used by owns(); kept for the tools.py calling convention
    if not tandoor.configured():
        return "Tandoor isn't set up yet, so I can't suggest anything to cook."
    try:
        picked = await suggest(http)
    except tandoor.TandoorError as e:
        return "I couldn't reach Tandoor just now, so I don't have a suggestion. (%s)" % str(e)[:80]
    if picked is None:
        return "I don't have any recipes tagged \"%s\" in Tandoor yet, so I don't have anything to suggest." % household.get("tandoor_dinner_keyword")
    record_suggestion(picked["recipe"])
    return picked["speech"]
