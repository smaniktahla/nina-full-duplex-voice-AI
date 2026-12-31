"""Utterances that must not depend on the tick model's speak/silent choice.

That model sometimes stays silent on a plain question, and the retry that should catch it judges the empty moment afterwards.
Pure text matching; no model calls."""
import re

_LEAD = r"(?:(?:hey|ok|okay|so|and|um|uh) )*(?:nina )?(?:so )?"
_ASKING = r"(?:who|what|where|when|why|how|which|is|are|am|was|can|could|do|does|did|will|would|should|have|has)\b"
_WHO = (r"(?:(?:do you know|can you tell(?: me)?|can you see|tell me|(?:do|can) you recogni[sz]e) )?"
        r"(?:who (?:is (?:it|this|that|there|here)|it is|this is|that is|am i|i am|do you see|can you see|is in front of you)|"
        r"whos (?:it|this|that|there|here))(?: right now)?|"
        r"(?:do|can) you recogni[sz]e (?:me|him|her|them|(?:this|that) (?:person|man|woman)(?: is)?)")


def _words(text):
    return " ".join(re.findall(r"[a-z]+", (text or "").lower().replace("'", "").replace("\u2019", "")))


def direct_question(text):
    """A finished, punctuated question of at least three words, such as "What happened to the volume?"."""
    words = _words(text)
    return (text or "").rstrip().endswith("?") and len(words.split()) >= 3 and bool(re.match(_LEAD + _ASKING, words))


def who_asked(text):
    """"Who is it?", "Who am I?", "Do you know who this is?": answered from the screen's own camera."""
    return bool(re.fullmatch(_LEAD + _WHO, _words(text)))


def who_answer(faces, voice="", about_self=False):
    """faces: one entry per face in view (enrolled name or None), or None when the camera could not be checked."""
    cap = lambda n: n[:1].upper() + n[1:]
    heard = ", but you sound like %s" % cap(voice) if voice else ""
    if faces is None:
        return "I couldn't check the camera just now%s." % heard
    if not faces:
        return "I don't see a face right now%s." % heard
    names = [cap(n) for n in faces if n]
    if len(faces) == 1:
        if names:
            return ("You look like %s." if about_self else "That looks like %s.") % names[0]
        return "I see someone, but I don't recognise the face%s." % heard
    known = " I recognise %s." % " and ".join(names) if names else " I don't recognise any of them."
    return "I can see %d people.%s" % (len(faces), known)
