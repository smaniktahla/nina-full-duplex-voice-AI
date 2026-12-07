"""Talks to Nina Live's /api/proactive endpoints. No Home Assistant imports, so it is testable on its own.

Every failure becomes a status the automation can branch on; nothing here raises for an unreachable server and nothing is retried
(a retried question could be asked twice). Only status "answered" carries an answer_id.
"""
import asyncio

import aiohttp

ASK_GRACE_S = 45                      # speaking the question plus the server's own margins, on top of the listening timeout


def text(value):
    """YAML reads an unquoted yes/no as a boolean; give back the word the author wrote."""
    if value is True:
        return "yes"
    if value is False:
        return "no"
    return str(value)


def normalize_answers(answers):
    out = []
    for a in answers:
        item = {"id": text(a["id"]), "sentences": [text(s) for s in a["sentences"]]}
        if "reply" in a:
            item["reply"] = str(a["reply"])
        out.append(item)
    return out


class NinaClient:
    def __init__(self, session, url, token, ssl=True):
        self.session, self.url, self.token, self.ssl = session, url.rstrip("/"), token, ssl

    async def _post(self, path, body, timeout):
        try:
            async with self.session.post(self.url + path, json=body, headers={"X-Nina-Service": self.token}, ssl=self.ssl,
                                         timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                try:
                    reply = await r.json(content_type=None)
                except ValueError:
                    reply = None
                if r.status in (200, 400) and isinstance(reply, dict) and reply.get("status"):
                    return reply
                return {"status": "error", "reason": "http_%d" % r.status}
        except asyncio.TimeoutError:
            return {"status": "error", "reason": "timeout_waiting_for_nina"}
        except (aiohttp.ClientError, OSError):
            return {"status": "unavailable", "reason": "unreachable"}

    async def announce(self, data):
        reply = await self._post("/api/proactive/announce", dict(data), 20)
        reply.setdefault("delivered_to", [])
        return reply

    async def ask(self, data):
        body = dict(data, answers=normalize_answers(data["answers"]))
        reply = await self._post("/api/proactive/ask", body, float(body.get("timeout", 15)) + ASK_GRACE_S)
        if reply.get("status") != "answered":
            reply["answer_id"] = None
        reply.setdefault("transcript", "")
        return reply
