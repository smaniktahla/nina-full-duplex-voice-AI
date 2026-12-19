"""Person-specific retrieval. All people and facts here are synthetic."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
import memory
import presence
from world.records import Records

SERVER = open(os.path.join(os.path.dirname(__file__), "..", "live", "server.py")).read()


def setup(tmp_path):
    r = Records(str(tmp_path / "w.sqlite3"))
    r.seed([{"speaker_id": "a1", "display_name": "Alex"}, {"speaker_id": "s1", "display_name": "Sam"}])
    return r


def person(r, name, *sources):
    b = presence.Belief(records=r)
    for source in sources:
        b.observe(source, name, 0)
    return b


def test_personal_facts_reach_only_their_established_subject(tmp_path):
    r = setup(tmp_path)
    alex = person(r, "Alex", "voice", "face")
    presence.hold(alex, "I ride a motorcycle", 0)
    presence.hold(alex, "The bins go out on Tuesday", 0, household_fact=True)
    assert memory.facts_for(r, memory.established(alex, 0)) == ["I ride a motorcycle", "The bins go out on Tuesday"]
    for other in (person(r, "Sam", "voice", "face"), person(r, "Alex", "face"), presence.Belief(records=r)):
        assert memory.facts_for(r, memory.established(other, 0)) == ["The bins go out on Tuesday"]
    claimed = presence.Belief(records=r)                                 # a visitor who says "yes" to "Are you Alex?"
    claimed.heard("my name is Alex", 0)
    claimed.observe("confirm", "Alex", 0)
    assert claimed.assess(0)["level"] == "established" and memory.established(claimed, 0) is None
    assert memory.locked(r, person(r, "Alex", "face"), 0) == "Alex" and memory.locked(r, alex, 0) == ""
    alex.occupants([("Alex", "face"), None], 0)                          # company: nothing personal is said
    assert memory.facts_for(r, memory.established(alex, 0)) == ["The bins go out on Tuesday"]


def test_legacy_facts_are_withheld_until_assigned_and_imported_once(tmp_path, capsys):
    r = setup(tmp_path)
    assert r.import_legacy(["My car is blue", "The wifi is downstairs"]) == 2
    alex = person(r, "Alex", "voice", "face")
    assert memory.facts_for(r, memory.established(alex, 0)) == []
    r.purge(now=10**10)                                                  # never expires while waiting for an owner
    car, wifi = [c["id"] for c in reversed(r.claims(limit=-1))]
    assert memory.main(["assign", str(car), "Alex"], r) == 0 and memory.main(["assign", str(wifi), "household"], r) == 0
    assert memory.main(["assign", str(car), "Nobody"], r) == 1
    assert memory.facts_for(r) == ["The wifi is downstairs"]
    assert memory.facts_for(r, memory.established(alex, 0)) == ["My car is blue", "The wifi is downstairs"]
    r.db.execute("DELETE FROM claim")
    assert r.import_legacy(["My car is blue"]) == 0                      # deleting must not bring them back


def test_remembered_facts_outlive_the_unconfirmed_limit(tmp_path):
    r = setup(tmp_path)
    b = presence.Belief(records=r)
    presence.hold(b, "The bins go out on Tuesday", 0, household_fact=True)
    presence.hold(b, "I like tea", 0)
    r.purge(now=10**10)
    assert [c["statement"] for c in r.claims(limit=-1)] == ["The bins go out on Tuesday"]


def test_forget_is_limited_and_asks_when_unsure(tmp_path):
    r = setup(tmp_path)
    alex = person(r, "Alex", "voice", "face")
    presence.hold(alex, "I like green tea", 0)
    presence.hold(alex, "I like black coffee", 0)
    sam = person(r, "Sam", "voice", "face")
    assert memory.forget(r, sam, 0, "green tea") == "none"               # not theirs
    assert memory.forget(r, alex, 0, "I like") == "several" and len(r.claims(limit=-1)) == 2
    assert memory.forget(r, alex, 0, "a") == "none"
    assert memory.forget(r, alex, 0, "coffee") == "forgotten" and len(r.claims(limit=-1)) == 1


def test_server_never_puts_the_old_fact_list_in_a_prompt():
    assert "persona(load_facts" not in SERVER and "facts = load_facts()" not in SERVER and "save_facts" not in SERVER
    assert SERVER.count("load_facts()") == 2                             # its definition and the one-time import
