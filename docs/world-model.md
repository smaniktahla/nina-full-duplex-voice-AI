# World model, first slice (WM-1)

Author: Claude (Claude Code on AI2).

Records what the cameras detected, when, and whether we were actually watching, so that a later question can be answered as "last seen at ..."
instead of a guess. Code: `live/world/`. Tests (synthetic data only): `tests/test_world.py`.

**Not wired up.** Nothing starts it, no voice request reaches it, and it sends no notifications.

## Configuration (private, never in the repo)
`world_cameras` in the household settings: `{"<Frigate camera name>": "<place name>"}`. Empty (the default) means off. Cameras in `frigate_hidden`
are excluded even if listed. The database is `~/.local/share/nina/world.sqlite3` (mode 0600; `NINA_WORLD_DB` overrides).

## What it stores
Event id, camera, object label from a fixed list, start and end times, and camera coverage intervals. No images, boxes, zones, sub labels or
identities. Events are removed 30 days after they were last seen. People, identity evidence and claims are separate tables
written by the voice server: see identity.md.

## Rules
- Observations are immutable and keyed by event id and kind: replayed or reordered input changes nothing.
- There is no "absent" state. No detection is not evidence that something is not there.
- A camera that is not delivering, or an intake that has stopped, reads as `unavailable` or `stale`, with the last sighting kept.
- Events read after downtime are recorded, but the downtime is still reported as a gap in coverage.

## Use (from code)
```python
from world import intake, query
from world.store import Store
store, cameras = Store(), intake.allowed_cameras()
intake.poll(store, intake.FrigateSource(), cameras, time.time())     # one pass; call about every 10 s
query.state(store, cameras, camera, "car", time.time())
query.last_seen(store, cameras, camera)
query.changes(store, cameras, camera, since, until)
```

## Still to do
A runner and unit file, a localhost query API, the voice intent, backup, and a check against real camera data.
Any later notification goes through the proactive dispatcher (`live/proactive.py`); explicit safety rules stay in Home Assistant and do not depend on this.
