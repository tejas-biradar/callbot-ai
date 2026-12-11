"""The 'how reps talk' layer of the harness (built from the domain team's findings): the
simulator can produce the situations that were found live, and nbq can mark a documented
limit so it stays a visible failing scenario."""

from __future__ import annotations

from callbot.apps import nbq
from callbot.legacy.tools.stress import (ACCOUNT_OPENERS, JOURNEYS, POSTPONE_LINES, RepSim,
                                 SIGNAL_BANK, plain_steps)


def test_the_on_treatment_journey_says_the_signal_at_first_contact():
    sim = RepSim("on_treatment_first_contact", seed=0, noise_p=0.0)
    assert sim.signal == "patients_on_treatment"
    t = sim.reply_to("g_patient_identified")
    assert t["signal"] == "patients_on_treatment" and t["text"] in SIGNAL_BANK["patients_on_treatment"]
    assert t["node"] == "" and not sim.done()
    # asked "has he decided?" a second time it would NOT repeat the signal - it answers the
    # journey's real steps instead
    t2 = sim.reply_to("g_treatment_ongoing")
    assert t2["node"] == "g_treatment_ongoing" and t2["answer"] == "ongoing"


def test_signal_steps_are_not_plain_steps():
    assert all(n != "@signal" for n, _a in plain_steps(JOURNEYS["on_treatment_first_contact"]))


def test_the_postpone_journey_declines_the_ready_check():
    sim = RepSim("postpone", seed=1, noise_p=0.0)
    o = sim.opener()
    assert o["noise"] == "postpone" and o["text"] in POSTPONE_LINES
    assert sim.done()


def test_some_openers_name_only_the_account_and_the_sim_answers_the_check():
    texts = {RepSim("clean_to_scheduled", seed=s, noise_p=0.0).opener()["text"] for s in range(40)}
    assert texts & set(ACCOUNT_OPENERS), "no account-only opener in 40 seeds"
    c = RepSim("clean_to_scheduled", seed=0, noise_p=0.0).confirm_hcp()
    assert "Fulton" in c["text"] and c["noise"] == "confirm_hcp"


def test_answers_in_one_breath_use_varied_joiners():
    sim = RepSim("clean_to_scheduled", seed=3, noise_p=0.0, ahead_p=1.0)
    steps = plain_steps(JOURNEYS["clean_to_scheduled"])
    t = sim.reply_to(steps[0][0])
    assert t["volunteered"] == [steps[1][0]]
    assert any(j in t["text"] for j in (" And ", ", and ", " - and ", ". Also, ", " Plus "))


# ---- nbq directives ----

def test_xfail_is_parsed_and_skipped_as_a_script_line():
    lines = ["@xfail next action behind an unanswered gate is not banked", "@expect stage=x", "hello"]
    assert nbq.parse_xfail(lines) == "next action behind an unanswered gate is not banked"
    assert nbq.parse_xfail(["@expect stage=x"]) == ""
    stage, expects, skips = nbq.parse_directives(lines)
    assert expects == ["stage=x"]


def test_print_verdict_marks_xfail_and_xpass(capsys):
    nbq.print_verdict({"passed": 1, "total": 2, "results": [
        {"name": "a", "ok": True, "detail": ""}, {"name": "b", "ok": False, "detail": "d"}],
        "xfail": "known limit"})
    out = capsys.readouterr().out
    assert "XFAIL" in out and "known limit" in out
    nbq.print_verdict({"passed": 2, "total": 2, "results": [], "xfail": "known limit"})
    assert "XPASS" in capsys.readouterr().out
