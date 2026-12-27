"""Retention policies, kept apart on purpose. Author: Claude (Claude Code on AI2).

Four kinds of data, four policies, each configurable on its own ("retention" in household.json, or env NINA_RETENTION as JSON):

  enrollment   voice profiles and enrollment photos. Never expired by any code: removed only by hand. Nothing here touches them.
  identity     temporary evidence of who was where: identity evidence, current beliefs, presence continuity (seconds).
  claims       things people said that were never confirmed as remembered (days). Remembered and legacy claims stay until forgotten.
  logs         diagnostic logs: server log, session telemetry (days). Applied only by scripts/rotate_logs.py, never at runtime.

The defaults are today's behaviour, so adding this changes nothing until a value is set. A value of 0 or a bad value falls back to the
default (it never means "keep nothing" by accident)."""
import json
import os

import household

DEFAULTS = {"identity_s": 24 * 3600, "claims_days": 30, "log_days": 7}


def config():
    try:
        value = json.loads(os.environ.get("NINA_RETENTION") or "null") or household.get("retention")
    except (ValueError, KeyError):
        value = None
    value = value if isinstance(value, dict) else {}
    return {k: v if isinstance(v := value.get(k), (int, float)) and not isinstance(v, bool) and v > 0 else d for k, d in DEFAULTS.items()}
