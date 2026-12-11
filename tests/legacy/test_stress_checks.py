"""The stress harness's own bookkeeping must see a signal-driven jump (stress on 3384df2:
four on_treatment_* calls jumped correctly and were failed by the checks)."""

from callbot.legacy.tools.stress import JOURNEYS, _stages_along, final_answers


def test_a_signal_step_is_not_an_answer_to_record():
    j = JOURNEYS["on_treatment_first_contact"]
    assert any(st[0] == "@signal" for st in j["steps"])
    assert "@signal" not in final_answers(j)
    assert final_answers(j)["g_treatment_ongoing"] == "ongoing"


def test_the_stage_a_jump_lands_on_counts_as_reached():
    path = ["g_patient_identified:yes", "g_treatment_ongoing:ongoing"]
    rows = [{"qg_stage": "unknown"}, {"qg_stage": "monitoring", "qg_jump": {"to": "g_treatment_ongoing"}}]
    assert "monitoring" in _stages_along(path, "unknown", rows)
    assert "unknown" in _stages_along(path, "unknown", rows)
