"""Minimal Tandoor Recipes client (REST API, bearer AccessToken).

Only what the meal-suggestion feature needs: list recipes carrying a given keyword/tag, list cook-log
entries (Tandoor's own "I made this" record: recipe, rating, free-text comment, timestamp), and create one.
Nothing about the Tandoor host or credentials is in the repository; both come from household.json
(`tandoor_url`, `tandoor_token`). The token is a Tandoor AccessToken (`tda_...`, from /api-token-auth/ or the
Settings -> API page), sent as `Authorization: Bearer <token>` - NOT the DRF "Token <token>" scheme Tandoor's
REST_FRAMEWORK settings do not enable.

Pure REST, no business logic: meal_ops.py decides what to suggest and how to score history; this module only
talks to Tandoor.
"""
from __future__ import annotations

import aiohttp

import household

PAGE_SIZE = 100
TIMEOUT = aiohttp.ClientTimeout(total=15)


class TandoorError(RuntimeError):
    pass


def configured() -> bool:
    return bool(household.get("tandoor_url") and household.get("tandoor_token"))


def _base() -> str:
    url = household.get("tandoor_url")
    if not url:
        raise TandoorError("Tandoor is not configured (tandoor_url in household.json)")
    return url.rstrip("/")


def _headers() -> dict:
    token = household.get("tandoor_token")
    if not token:
        raise TandoorError("Tandoor is not configured (tandoor_token in household.json)")
    return {"Authorization": "Bearer " + token, "Accept": "application/json"}


async def _get_all(http, path: str, params: dict) -> list[dict]:
    """Follow Tandoor's DRF pagination (count/next/previous/results) until exhausted."""
    out: list[dict] = []
    url = _base() + path
    q = dict(params, page_size=PAGE_SIZE)
    while url:
        async with http.get(url, headers=_headers(), params=q, timeout=TIMEOUT) as r:
            if r.status >= 400:
                raise TandoorError("Tandoor returned HTTP %d for %s" % (r.status, path))
            body = await r.json()
        if not isinstance(body, dict) or "results" not in body:
            raise TandoorError("unexpected Tandoor response for %s" % path)
        out.extend(x for x in body["results"] if isinstance(x, dict))
        url, q = body.get("next"), {}          # `next` is already a full URL with its own query string
    return out


async def keyword_id(http, name: str) -> int | None:
    """The id of the keyword/tag with this exact name (case-insensitive), or None if it does not exist."""
    rows = await _get_all(http, "/api/keyword/", {"query": name})
    for row in rows:
        if str(row.get("name", "")).strip().lower() == name.strip().lower():
            return row.get("id")
    return None


async def recipes_by_keyword(http, keyword_id_: int) -> list[dict]:
    """[{id, name, description}] for every recipe carrying this keyword."""
    rows = await _get_all(http, "/api/recipe/", {"keywords": keyword_id_})
    return [{"id": r["id"], "name": r.get("name") or "", "description": r.get("description") or ""} for r in rows if r.get("id") is not None]


async def cook_logs(http, recipe_id: int | None = None) -> list[dict]:
    """[{recipe, rating, comment, created_at}], newest first, optionally for one recipe only."""
    params = {"recipe": recipe_id} if recipe_id is not None else {}
    rows = await _get_all(http, "/api/cook-log/", params)
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows


async def create_cook_log(http, recipe_id: int, rating: int | None, comment: str) -> dict:
    """POST one cook-log entry. Raises TandoorError on failure."""
    body = {"recipe": recipe_id, "comment": comment[:1000]}
    if rating is not None:
        body["rating"] = rating
    async with http.post(_base() + "/api/cook-log/", headers=_headers(), json=body, timeout=TIMEOUT) as r:
        if r.status not in (200, 201):
            raise TandoorError("Tandoor refused the cook-log write (HTTP %d)" % r.status)
        return await r.json()
