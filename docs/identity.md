# Who is at this screen: voice and face (`live/identity.py`)

On screens listed in `face_match_screens` (private `household.json`, or env `NINA_FACE_SCREENS`), speaking to Nina also takes one
frame from **that screen's own camera** (`endpoint_cameras`) and asks the local CompreFace service (`NINA_COMPREFACE_SSH`) who is in it.
The reply model is told a name only as strongly as the evidence supports:

| Voice | Faces in view | Told to the model |
|---|---|---|
| A | exactly A | A, voice and face agree |
| A | none, unmatched, or A among several | probably A |
| none | exactly one, A | A is in front of the screen; the words may not be theirs |
| A | someone else only | nothing |
| none | several or unmatched | nothing |

No frame, embedding or score is stored. Logs carry counts, not names. Identity is information, never permission: scheduling still
uses the voice match only. Enrolment is done by the owner in CompreFace; the subject name must equal the voice profile's display name.
A face counts when its best subject scores at least 0.85 and beats the next *different* subject by 0.10. The CompreFace helper
must therefore ask for many predictions (`prediction_count=100`): with 2, a person enrolled with several photos fills both slots.

Off switch: remove the screen from the list and restart.
