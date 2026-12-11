# Frigate vision and the visual journal

Author: Claude (Claude Code on AI1).

Nina can look at your cameras when asked. Frigate keeps doing detection, tracking and recording; a **local** vision model only looks at what is
retrieved for a question. Nothing leaves the LAN. If Frigate or the model is down, Nina says so and carries on.

## Configuration (private, never in the repo)
`~/.config/nina/household.json` (see `live/household.example.json`) or environment variables, read at every start:

| Key | Meaning |
|---|---|
| `frigate_url` (env `NINA_FRIGATE_URL`) | Frigate base URL |
| `vision_url` (env `NINA_FRIGATE_VISION_URL`) | OpenAI-compatible local model with image and video input (a llama.cpp server with an mmproj) |
| `frigate_aliases` | spoken name to camera, e.g. `{"driveway": "Driveway_Cam"}` (each camera's own name also works) |
| `frigate_outdoor` | cameras used for "outside" questions |
| `frigate_hidden` | cameras Nina must never look at |
| `frigate_journal_cameras`, `frigate_journal_labels` | what the visual journal records (empty = journal off) |

Camera questions are off unless both URLs are set. `NINA_LLAMA_URL` points a trial instance at a different conversation model.

## How a question is handled (`live/frigate_vision.py`)
| Question shape | Looks at |
|---|---|
| present tense ("what's happening in the driveway", "is the garage door open") | one live frame |
| order or motion over time ("before the alert", "did someone leave a package") | the newest matching event: native video up to 45 s, otherwise 12 ordered frames |
| summaries and stretches of time ("recent porch events", "has the dog been outside") | a few frames from each recent event, or spot checks of the recording when nothing was detected |
| "when was the last time...", "how many times..." | the visual journal first (instant), then the recordings |

The reply prompt separates what is visible from guesses, says when the footage cannot answer, and forbids naming people from their faces.
`TOOL_SCHEMAS` exposes the same abilities to any tool-calling agent (`list_cameras`, `get_camera_snapshot`, `find_camera_events`, `get_event_clip`,
`analyze_camera_image`, `analyze_camera_video`, `query_camera_history`).

## Failure behavior
Every answer path returns speakable text and never raises: camera system down, model down or timing out, missing recording, unknown camera, or any
unexpected error each produce a short spoken explanation. Three model failures in a row open a 60-second breaker so Nina does not keep waiting on a dead
model. At most two vision requests run at once, in a worker thread, so the conversation is never blocked.

## Visual event journal (`live/visual_journal.py`, `nina-journal.service`)
Not continuous video processing. Only events Frigate already detected, on the cameras listed in `frigate_journal_cameras`, are described, in one sentence
from three frames, at most 3 per minute and 60 per hour, only when the model has an idle slot, on slot 0 so the voice slot is never queued behind it.
Entries (timestamp, camera, label, sentence, links to Frigate's clip and thumbnail) live in a mode-0600 SQLite database with full-text search under
`~/.local/share/nina/`. The footage itself stays in Frigate and expires with Frigate's retention.
`python live/visual_journal.py search "dog backyard" --hours 48`

## Rollback
Remove `vision_url` (or `NINA_FRIGATE_VISION_URL`) and restart `nina-voice.service`: camera questions switch off and everything else is unchanged.
Stop the journal with `systemctl --user disable --now nina-journal.service`. `scripts/rollback_voice.sh` returns to the previous release.

## "What do you see?" from the screen you are talking to (`live/vision.py`)

The plain question ("what do you see", "what do you see right now") is answered by code, not by a model: it looks through the
camera attached to the **screen that asked** and describes one frame with the local vision model. Named places ("what do you see
in the driveway") still go to Frigate, above.

Map each endpoint to its camera in the private `household.json` (or env `NINA_ENDPOINT_CAMERAS`, JSON):

```json
"endpoint_cameras": {"office": "http://<kiosk>:8769/snapshot.jpg", "kitchen": "ssh:<user>@<host>"}
```

Endpoint names are the ones in `NINA_ENDPOINT_NAMES` (the declared screen, else the peer address). A URL value is fetched
directly (the kiosk's `webcam-mjpeg.service`, see `kiosk-host/cn60/`); an `ssh:` value runs the older snapshot-over-SSH hop.
With a map, a screen that is not listed says "I don't have a camera on this screen" instead of borrowing another room's camera.
With no map, the single `NINA_CAMERA_SSH` camera is used for everyone, as before. A camera that does not answer within 6 s
(one retry) is reported as "the camera didn't answer", not as a vision-service failure.
