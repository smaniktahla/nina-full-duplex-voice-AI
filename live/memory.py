"""Which remembered statements may be used in this conversation, and by whom.

Claims in the world database are the source of truth (world/records.py). Household facts are for everyone. A personal fact is used
only for its subject, and only while that person is established and alone at the screen. Facts saved before claims existed have no
owner: they are withheld until the owner assigns them, here:

    python live/memory.py list
    python live/memory.py assign <id> household | <name>
    python live/memory.py forget <id>
"""
import sys

LIMIT = 60                  # newest facts given to the model
MIN_FORGET = 3


def established(belief, t):
    """Entity id of the person whose personal facts may be used now, else None."""
    a = belief.assess(t)
    sensed = any(source in ("voice", "face", "face_weak") for source, _ in a["sources"])
    if a["level"] != "established" or not sensed or belief.crowded(t):      # saying who you are is not enough on its own
        return None
    return belief.person(a["name"])[1]


def _usable(records):
    return [c for c in reversed(records.claims(limit=-1)) if c["details"].get("promoted")]


def _mine(claim, person):
    return bool(claim["details"].get("household")) or bool(person) and claim["subject_id"] == person


def facts_for(records, person=None):
    """Statements usable by `person` (None: household only), oldest first."""
    if not records:
        return []
    return list(dict.fromkeys(c["statement"] for c in _usable(records) if _mine(c, person)))[-LIMIT:]


def locked(records, belief, t):
    """Name of a probable but not established person who has facts that are being withheld, else ""."""
    a = belief.assess(t)
    if not records or a["level"] not in ("likely", "tentative") or belief.crowded(t):
        return ""
    key, person, name = belief.person(a["name"])
    if not person or key in belief.asked_ever:
        return ""
    return name if any(c["subject_id"] == person and not c["details"].get("household") for c in _usable(records)) else ""


def locked_note(name):
    return ("{there are things on file about %s that you may only use once they confirm who they are. If what was said depends on "
            "them, ask 'Are you %s?'}" % (name, name)) if name else ""


def forget(records, belief, t, words):
    """"forgotten", "several" (nothing deleted: ask which) or "none". Only what this speaker may see can be deleted."""
    words = (words or "").strip().casefold()
    if not records or len(words) < MIN_FORGET:
        return "none"
    person = established(belief, t)
    hits = [c for c in records.claims(limit=-1) if words in c["statement"].casefold()
            and (c["interaction"] == belief.interaction or c["details"].get("promoted") and _mine(c, person))]
    if not hits:
        return "none"
    if len({c["statement"].casefold() for c in hits}) > 1:
        return "several"
    for c in hits:
        records.delete_claim(c["id"])
    return "forgotten"


def main(argv, records=None):
    from world.records import Records
    records = records or Records()
    people = {e: n for e, n, _, _ in records._people()}
    if argv[:1] == ["list"]:
        for c in reversed(records.claims(limit=-1)):
            d = c["details"]
            owner = "household" if d.get("household") else people.get(c["subject_id"], "")
            state = owner if d.get("promoted") else ("UNASSIGNED (legacy)" if d.get("legacy") else "held")
            print(c["id"], "[%s]" % state, c["statement"])
        return 0
    if argv[:1] == ["assign"] and len(argv) == 3 and argv[1].isdigit():
        claim_id, who = int(argv[1]), argv[2]
        person = None if who.casefold() == "household" else records.resolve(who)
        if who.casefold() != "household" and not person:
            print("unknown person:", who, "(known: %s)" % ", ".join(sorted(people.values())))
            return 1
        if not records.assign(claim_id, person[0] if person else None):
            print("no such claim:", claim_id)
            return 1
        print("assigned", claim_id, "to", person[1] if person else "household")
        return 0
    if argv[:1] == ["forget"] and len(argv) == 2 and argv[1].isdigit():
        records.delete_claim(int(argv[1]))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
