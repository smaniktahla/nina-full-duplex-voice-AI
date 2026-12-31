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


def test_who_questions():
    for text in ("Who is it?", "who am I?", "Do you know who it is?", "Who do you see right now?", "Hey Nina, who's this?",
                 "Do you recognize who that is?", "Can you recognise me?", "Do you recognize this man?"):
        assert questions.who_asked(text), text
    for text in ("Who is at the front door?", "Who won the game?", "Who is this song by?", "I wonder who it is going to be",
                 "Do you recognize that song?"):
        assert not questions.who_asked(text), text


def test_who_answers_say_only_what_matched():
    a = questions.who_answer
    assert a(["alex"]) == "That looks like Alex." and a(["alex"], about_self=True) == "You look like Alex."
    assert a([None]) == "I see someone, but I don't recognise the face."
    assert a([], "sam") == "I don't see a face right now, but you sound like Sam."
    assert a(["alex", None]) == "I can see 2 people. I recognise Alex."
    assert a(None).startswith("I couldn't check")


def test_bare_hey_still_asks_the_camera(monkeypatch):
    monkeypatch.setattr(vision, "configured", lambda: True)
    for text in ("Hey, what do you see?", "Okay Nina, what do you see?", "what do you see"):
        assert vision.requested(text), text
    assert not vision.requested("tell me what you see in this document")


def test_server_forces_a_reply_to_a_question_only_once():
    assert SERVER.count('self.question_due and not text') == 1
    assert 'self.sess.state == ACTIVE and questions.direct_question(text)' in SERVER
    assert SERVER.count("self.question_due = False") >= 3
