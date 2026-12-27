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

Recent state lives in memory (the tracker); the database is indexed by interaction, person
and time. 

## What the model is told (`live/memory.py`)

Claims are the source of truth. Household facts go to everyone. A personal fact goes only to its subject, while that person is
established, seen or heard (saying a name or "yes" is not enough on its own) and alone at the screen. The decision model's standing prompt holds household facts only. If a probable person has
facts on file, the reply model is told to ask "Are you …?" rather than use them. History that carried personal facts is dropped
when the person changes. A held fact is announced aloud. "Forget …" deletes only what the speaker may see, and asks when
several match.

**Legacy facts** (the old `profile.json` list) are imported once as unowned claims, used by nobody until assigned with
`python live/memory.py list` and `assign <id> household|<name>`. `profile.json` is left as it was and no longer written.
Limit: whether a fact is personal is decided by its wording, so a personal fact phrased impersonally is treated as household.

**Permissions.** Nothing reads this belief except the reply prompt and memory recall, which it can only narrow. Scheduling still uses a voice match only.

## Setup

Screens listed in `face_match_screens` (private `household.json`, or env `NINA_FACE_SCREENS`) use the camera: one frame from
**that screen's own camera** (`endpoint_cameras`) goes to the local CompreFace service (`NINA_COMPREFACE_SSH`). No frame,
embedding or score is stored; logs carry levels and counts, not names. A face counts when its best subject beats the next
*different* subject by 0.10, so the CompreFace helper must ask for many predictions (`prediction_count=100`). Enrolment is done
by the owner in CompreFace; the subject name must equal the voice profile's display name. Off switch: remove the screen.

## Retention

Four kinds of data, four separate policies (`live/retention.py`; set `"retention"` in `household.json` or env `NINA_RETENTION` as JSON). The defaults are the behaviour before this existed, so nothing changes until a value is set. 0 or a bad value falls back to the default.

| Data | Policy | Default |
|---|---|---|
| Enrollment (voice profiles, enrollment photos) | Never expired by code; removed by hand only | n/a |
| Temporary identity evidence (evidence, beliefs, presence continuity) | `identity_s` seconds, purged hourly | 86400 |
| Claims never confirmed as remembered | `claims_days` days; remembered and legacy claims stay until forgotten | 30 |
| Diagnostic logs (server log, session telemetry) | `log_days` days, applied only by `scripts/rotate_logs.py` | 7 |

`scripts/rotate_logs.py` is a dry run by default and is not scheduled. `--rotate` archives a log into a dated `.gz` (copy, then empty the original) and deletes nothing; `--prune` deletes only archives it made that are older than `log_days`. Log lines carry no dates, so age is the archive's date. Remembered fact text is no longer written to the server log or session telemetry.
