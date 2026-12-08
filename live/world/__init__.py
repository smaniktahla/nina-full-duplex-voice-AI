"""World model, first slice (WM-1): what the cameras detected, when, and whether we were actually watching. Author: Claude (Claude Code on AI2).

    intake.py  Frigate event records -> immutable observations; camera health -> coverage intervals
    store.py   SQLite (WAL) schema, migrations, writes, retention
    query.py   state, last seen, changes

Nothing here runs by itself: no service, no model calls, no images, no notifications. Off unless `world_cameras` is configured
(private household settings). Any later notification goes through the proactive dispatcher (proactive.py), never from here.
"""
