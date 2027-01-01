"""Plain questions and "who is it?" must not depend on the tick model. All names here are synthetic."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
import questions
import vision

SERVER = open(os.path.join(os.path.dirname(__file__), "..", "live", "server.py")).read()


def test_direct_questions():
    for text in ("What happened to the volume?", "who is it?", "Do you know who it is?", "Hey, what do you see?", "Okay, can you hear me?"):
        assert questions.direct_question(text), text
    for text in ("I love the tracker.", "what's going on around the house.", "Hello?", "Really?", "These are all dashboards?",
                 "What happened to the volume"):
        assert not questions.direct_question(text), text



def test_who_answers_say_only_what_matched():
    a = questions.who_answer
    assert a(["alex"]) == "That looks like Alex." and a(["alex"], about_self=True) == "You look like Alex."
    assert a([None]) == "I see someone, but I don't recognise the face."
    assert a([], "sam") == "I don't see a face right now, but you sound like Sam."
    assert a(["alex", None]) == "I can see 2 people. I recognise Alex."
    assert a(None).startswith("I couldn't check")



def test_server_forces_a_reply_to_a_question_only_once():
    assert SERVER.count('self.question_due and not text') == 1
    assert 'self.sess.state == ACTIVE and questions.direct_question(text)' in SERVER
    assert SERVER.count("self.question_due = False") >= 3
