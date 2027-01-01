# Looking through a kiosk camera

"What do you see?", "do you see a package on the counter?", "look again" and "what about now" make Nina fetch one fresh frame from the
camera of the screen that asked, ask the local vision model about it (the question, if there is one, goes with the image), and say the
answer. Nothing runs continuously and no frame is kept: it is fetched, shown if a popup is configured, and dropped. Without a fresh frame
or without the model she says which one failed and describes nothing.

Cameras are mapped per screen in `endpoint_cameras` (household.json, private): `http://host:port/snapshot.jpg` for a camera that serves
snapshots, or `ssh:user@host` for the Kinect, which is reached through the `snapshot` wrapper over SSH
(`kiosk-host/n5105/kinect/`). Use the address the kiosk really has: a stale one makes the screen look like it has no camera. The server's
`NINA_ENDPOINT_NAMES` and `NINA_ROUTE_SCREENS` also key kiosks by address and need the same update when it changes.

When `endpoint_live` (household.json, private) has an entry for the asking screen, her own camera's live feed opens on that kiosk at once and stays up for a minute, e.g. `{"office": "http://127.0.0.1:8769/detect.mjpeg", "kitchen": "http://127.0.0.1:8768/detect.mjpeg"}`. Use the kiosk's loopback address: both camera services only let their own kiosk's browser see the stream. Without an entry she shows the still picture as before.

Every look logs `VISION endpoint=… capture_ms=… inference_ms=… total_ms=…` (numbers only).

## Health for the dashboard

`GET /api/status` (service, admin or proactive token) returns `{"ok": bool, "problems": [...], "voice": …, "cameras": …, "vision_model": …}`:
whether each expected kiosk is connected and how often it dropped in the last hour, whether each camera gave a fresh frame (a frame is
fetched and dropped; the vision model is only asked its `/health`), and the last inference time. Probes are cached for 30 s. For
management by exception, show a Home Assistant tile only when `ok` is false and list `problems`, for example a REST binary sensor on
`$.ok` (device class problem, inverted) with `problems` as an attribute.

## Connection drops

A kiosk whose voice client reconnects about once a minute is usually a network problem, not Nina: check the kiosk's own journal for
"conflict detected for IP address" (two devices claiming one address) and for carrier loss. Give the kiosk a DHCP reservation or a
static address outside the pool.

## When Nina uses the camera

The model decides by meaning: each finished sentence gets one short call (`live/camera_router.py`) that answers look, who or none. There is no list of wordings. After changing that prompt or the model, run `python scripts/eval_camera_router.py`.
