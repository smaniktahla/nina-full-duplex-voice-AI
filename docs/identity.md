# Who Nina thinks she is talking to (`live/identity.py`, `live/presence.py`)

Identity is a belief about the current interaction, not a yes/no answer and never permission.

| Signal | Source | Fades (half-life) |
|---|---|---|
| voice | speaker profile match | 2 min |
| camera | face match on that screen's own camera (0.85+; 0.75 to 0.85 counts as weak) | 1 min |
| "my name is …", "I'm …" (enrolled names only for the latter) | what was said | 10 min |
| "yes" or "no" to "Are you …?" | what was said | 10 min |

Repeating a signal strengthens it up to a cap. Evidence for another name and corrections ("I'm not …", "that's not me") weaken
or remove it.

## Three separate things

| | What it is | Ends |
|---|---|---|
| Conversation | the belief built from this conversation's evidence | when the session ends, after `idle_reset_s` of silence, or when typed input follows speech |
| Presence continuity | who was last directly observed at a screen | by age, or by an observed change of person |
| Speaker | who is saying the words now (voice, what was said; a face only when it is the only one) | with the conversation |

**Restored presence is dated evidence**, only on screens with a camera. These values are an **initial trial**, not settled
behaviour (`identity_continuity` in `household.json`): "probably X" for `likely_s` (600) after the last direct observation,
then "might be X" until `tentative_s` (3600), then nothing. It cannot establish anyone, cannot release a held memory, and
restoring it does not renew it. It ends on: another person's voice, face or introduction; a correction; conflicting evidence;
several people in view; or `unmatched_looks` (2) separate looks at an unrecognised face (one only weakens it). Seeing nobody
changes nothing. Limit: the camera looks only when someone speaks or wakes Nina, so a silent change of person is not seen.

**Several occupants** are stated to the model for `occupants_ttl_s` (60): Nina must not assume which of them is speaking, and
nothing is carried forward from that moment.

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
| `continuity` | per screen, who was last directly observed | 24 hours at most |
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
