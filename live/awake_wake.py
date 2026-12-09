"""The wake phrase heard while Nina is already awake (IDLE after a quiet spell, or ACTIVE).

While she is asleep the phrase is matched by `wake_check` in the voice server. Once the session is IDLE or ACTIVE, a "Hey Nina" used to be ordinary
speech for the reply model, which often stays silent for a bare greeting: the person was clearly addressing her and got nothing, and the session
timed out two seconds later. Code now decides it, like the asleep path does.

  ""         not a wake phrase
  "bare"     "Hey Nina" alone: engage the session (IDLE -> ACTIVE, or restart the inactivity clock) and greet
  "command"  "Hey Nina, <something>": engage the session; the rest flows to the reply model as usual

Pure, stdlib only. The regex and the token set are the voice server's own (live/wake.py), so both paths agree on what counts as the phrase.
"""
import re


def classify(text, wake_regex, wake_tokens):
    t = (text or "").strip()
    if not t or not re.search(wake_regex, t, re.I):
        return ""
    words = [re.sub(r"[^a-z]", "", w.lower()) for w in t.split()]
    return "bare" if all(w == "" or w in wake_tokens for w in words) else "command"
