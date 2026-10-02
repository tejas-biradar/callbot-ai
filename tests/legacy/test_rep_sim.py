"""The simulated rep must behave like a rep, or the stress harness blames the bot for its own
mistakes.

Stress round 1 failed two calls whose classifier reads were all correct: the bot re-asked a
question, and the sim answered the NEXT planned question instead - so every later answer was
recorded one gate early.
"""

from __future__ import annotations

from callbot.legacy.tools.stress import RepSim, plain_steps, JOURNEYS

JOURNEY = "clean_to_scheduled"


def _sim() -> RepSim:
    return RepSim(JOURNEY, seed=0, noise_p=0.0)


def test_a_re_asked_question_gets_the_same_answer():
    sim = _sim()
    first_node, first_answer = plain_steps(JOURNEYS[JOURNEY])[0]
    sim.reply_to(first_node)
    again = sim.reply_to(first_node)
    assert again["node"] == first_node and again["answer"] == first_answer
    assert again["repeat"] and not again["off_plan"]


def test_repeating_does_not_consume_a_later_step():
    sim = _sim()
    steps = plain_steps(JOURNEYS[JOURNEY])
    sim.reply_to(steps[0][0])
    sim.reply_to(steps[0][0])
    nxt = sim.reply_to(steps[1][0])
    assert nxt["node"] == steps[1][0] and not nxt.get("repeat")


def test_nothing_asked_volunteers_the_next_unused_step():
    sim = _sim()
    steps = plain_steps(JOURNEYS[JOURNEY])
    sim.reply_to(steps[0][0])
    vol = sim.reply_to("")
    assert vol["node"] == steps[1][0] and vol["off_plan"]


def test_answering_ahead_says_the_next_planned_answer_in_the_same_line():
    sim = RepSim(JOURNEY, seed=0, noise_p=0.0, ahead_p=1.0)
    steps = plain_steps(JOURNEYS[JOURNEY])
    t = sim.reply_to(steps[0][0])
    assert t["volunteered"] == [steps[1][0]]
    assert steps[1][0] in sim.used                       # it will not be volunteered again
    again = sim.reply_to(steps[1][0])                    # asked anyway: same answer, a repeat
    assert again.get("repeat") and again["answer"] == steps[1][1]


def test_no_ahead_by_default():
    sim = _sim()
    steps = plain_steps(JOURNEYS[JOURNEY])
    assert sim.reply_to(steps[0][0])["volunteered"] == []
