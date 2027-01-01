#!/usr/bin/env python3
"""Check the camera router against the live model on many phrasings. Run after changing its prompt or the model:
    python scripts/eval_camera_router.py [http://localhost:8080]"""
import asyncio
import json
import os
import sys

import aiohttp

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "live"))
import camera_router                                                           # noqa: E402


async def main(url):
    cases = json.load(open(os.path.join(ROOT, "tests", "camera_phrasings.json")))
    misses = total = 0
    async with aiohttp.ClientSession() as http:
        for want, phrases in cases.items():
            for phrase in phrases:
                got = await camera_router.classify(http, url, phrase) or "none"
                total += 1
                if got != want:
                    misses += 1
                    print("MISS want %-4s got %-4s %s" % (want, got, phrase))
    print("%d/%d routed as expected" % (total - misses, total))
    return 1 if misses else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080")))
