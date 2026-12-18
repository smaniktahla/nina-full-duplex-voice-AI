# Who Nina thinks she is talking to (`live/identity.py`, `live/presence.py`)

Identity is a belief about the current interaction, not a yes/no answer and never permission.

| Signal | Source | Fades (half-life) |
|---|---|---|
| voice | speaker profile match | 2 min |
| camera | face match on that screen's own camera (0.85+; 0.75 to 0.85 counts as weak) | 1 min |
| "my name is …", "I'm …" (enrolled names only for the latter) | what was said | 10 min |
| "yes" or "no" to "Are you …?" | what was said | 10 min |

Repeating a signal strengthens it up to a cap. Evidence for another name and corrections ("I'm not …", "that's not me") weaken
or remove it. Everything is dropped when the session ends, after 2 minutes of silence, and when typed input follows speech.
Conversation context is the belief carried between sentences of one interaction.

| Level | Meaning | What Nina may do |
|---|---|---|
| established | two kinds of signal agree, or they confirmed it | use the name; personal facts are remembered |
| likely | one good signal | greet by name; ask "Are you …?" only if the answer depends on it, once |
| tentative | weak evidence | not use the name unprompted |
| conflict | two people nearly equally supported | use neither; ask if it matters |

**Memory.** A personal fact ("my …", "the user …", an enrolled name) heard before the identity is established is held in
`~/.local/share/nina/provisional_memories.json` (0600, 30 days), with the interaction id and what was believed. It moves to
long-term memory only if that same interaction establishes that person. Household facts are remembered as before.

**Permissions.** Nothing reads this belief except the reply prompt and memory. Scheduling still uses a voice match only.

## Setup

Screens listed in `face_match_screens` (private `household.json`, or env `NINA_FACE_SCREENS`) use the camera: one frame from
**that screen's own camera** (`endpoint_cameras`) goes to the local CompreFace service (`NINA_COMPREFACE_SSH`). No frame,
embedding or score is stored; logs carry levels and counts, not names. A face counts when its best subject beats the next
*different* subject by 0.10, so the CompreFace helper must ask for many predictions (`prediction_count=100`). Enrolment is done
by the owner in CompreFace; the subject name must equal the voice profile's display name. Off switch: remove the screen.
