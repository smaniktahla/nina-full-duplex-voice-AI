"""Does this sentence need the screen's camera? The model decides by meaning: "look" (see what is there), "who" (identify a person) or neither.
One short, grammar-constrained call to the same llama-server, so no list of wordings has to be kept."""
import asyncio

import aiohttp

SYSTEM = (
    "You route what a person says to a home voice assistant. The assistant's screen has a camera and knows the household's faces. "
    "Answer with one word.\n"
    "look: answering needs SEEING what is in front of the screen now (the room, the view, the person's appearance or clothing, something they hold "
    "or point at, or looking again).\n"
    "who: the answer is the identity of a person here (who someone visible is, who is here or came in, who the speaker is, or recognising a face).\n"
    "none: everything else, including the home's devices and doors, weather, calendar, timers, songs, public figures, general knowledge, "
    "facts the person told you, and figures of speech such as 'I see'.")
GRAMMAR = 'root ::= "look" | "who" | "none"'
TIMEOUT_S = 2


def prompt(text):
    return ("<|im_start|>system\n%s<|im_end|>\n<|im_start|>user\n%s<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
            % (SYSTEM, text.replace("<|", "< |")[:400]))


async def classify(http, llama_url, text):
    """"look", "who" or None. A failure is None: the reply model then answers as it would have."""
    body = {"prompt": prompt(text), "n_predict": 3, "temperature": 0, "cache_prompt": True, "grammar": GRAMMAR}
    try:
        async with http.post(llama_url + "/completion", json=body, timeout=aiohttp.ClientTimeout(total=TIMEOUT_S)) as response:
            if response.status != 200:
                return None
            word = (await response.json()).get("content", "").strip()
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        return None
    return word if word in ("look", "who") else None
