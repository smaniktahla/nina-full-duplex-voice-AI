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

**Memory.** Every remembered statement is recorded as a claim with who probably said it. A personal one ("my …", "the user …",
an enrolled name) reaches long-term memory only if the speaker is established, then or later in the same interaction. Household
facts are remembered as before.

## Records (`live/world/records.py`, in the world database)

The tracker is the first consumer; memory uses the same ids.

| Table | Holds | Lifetime |
|---|---|---|
| `entity` | people: stable id; name and aliases are labels | until removed |
| `evidence` | observed: time, screen, source, candidate, strength, expiry. Unknown names stay unresolved | 24 hours |
| `belief` | current belief per interaction, with the evidence supporting it | 24 hours |
| `claim` | said: statement (never rewritten), screen, interaction, subject; statement confidence unassessed | 30 days unless established |
| `attribution` | who said a claim and how sure: rows are added, never changed | with its claim |
| `relationship` | entities linked, with evidence. No writer yet | |

"Forget …" deletes matching claims. Recent state lives in memory (the tracker); the database is indexed by interaction, person
and time. The prompt still loads the existing long-term fact list, not the claim history.

**Permissions.** Nothing reads this belief except the reply prompt and memory. Scheduling still uses a voice match only.

## Setup

Screens listed in `face_match_screens` (private `household.json`, or env `NINA_FACE_SCREENS`) use the camera: one frame from
**that screen's own camera** (`endpoint_cameras`) goes to the local CompreFace service (`NINA_COMPREFACE_SSH`). No frame,
embedding or score is stored; logs carry levels and counts, not names. A face counts when its best subject beats the next
*different* subject by 0.10, so the CompreFace helper must ask for many predictions (`prediction_count=100`). Enrolment is done
by the owner in CompreFace; the subject name must equal the voice profile's display name. Off switch: remove the screen.
