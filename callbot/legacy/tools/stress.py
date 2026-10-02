"""Stress the INLEXZO/OS query-graph flow with PARAPHRASED reps and injected noise.

    python -m callbot.legacy.tools.stress --list
    python -m callbot.legacy.tools.stress --journeys all --seeds 3 --noise 0.25
    python -m callbot.legacy.tools.stress --until-converged --max-rounds 5

Why this exists: `qa_suite` replays fixed scripts, so it proves the happy path and nothing
else. A real rep never says "No barriers on the patient side" - they say "nah she's good to
go", they wander off about parking, they ask the bot a question mid-debrief, they correct
themselves. This harness generates those calls:

  * JOURNEYS - a path through the product tree as (node, answer) pairs. The rep's line for
               each step is drawn from a PHRASE BANK of natural variants (never the topic
               text), so the classifier must read MEANING, not match wording.
  * RepSim   - a RESPONSIVE rep: it is told which tree node the bot actually asked and
               answers THAT one. A rep who recites a script regardless of the question
               would score the bot against the wrong node and manufacture fake failures.
  * NOISE    - off-domain chatter, questions to the bot, confusion, corrections, filler,
               injected between steps. Noise must NOT advance the tree - that is asserted.

Each run reports, per journey: whether the tree reached the expected stage, conversation
quality (no repeats, off-domain declined, AE routed, no id leaks) and latency + speculation
hit rate. `--until-converged` repeats with fresh paraphrases until pass rate and p50 stop
moving - the signal that the flow has actually settled rather than passed once.
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Optional

REP_ID, HCP_ID, PRODUCT = "os_001", "hcp_uro_fulton", "INLEXZO"


# ---- phrase banks -------------------------------------------------------------------
# What a rep ACTUALLY says for each (node, answer). Never the node's topic text - the
# classifier has to judge meaning. Several variants per cell; the seed picks one.

OPENERS = [
    "Hey, just wrapped up with Dr. Fulton over at the Uro Group.",
    "Hi - finished at The Uro Group a few minutes ago, saw Fulton.",
    "Just got out of my visit with Dr. Fulton.",
    "Morning, done with Fulton at the urology group.",
]

# Openers that name only the ACCOUNT - the bot must check who ("was that Dr. Fulton?") and
# the sim answers that check (domain team: "I have met at boston medical center" went
# straight into the debrief).
ACCOUNT_OPENERS = [
    "Just left the Uro Group.",
    "I was at the urology practice this morning.",
    "Back from Boston Medical Center.",
]
HCP_CONFIRM_LINES = ["Yes, Dr. Fulton.", "Yeah, Fulton.", "That's right, Fulton."]
# Declining the ready-check: the bot must postpone, not start the debrief.
POSTPONE_LINES = ["Not at the moment.", "Not now, I'm driving.", "Can we do this later?",
                  "Give me ten minutes."]
# Patients already ON treatment, stated at first contact: the walk must jump to monitoring
# (the tree's `patients_on_treatment` signal), never ask "has he decided to prescribe?".
SIGNAL_BANK: dict[str, list[str]] = {
    "patients_on_treatment": [
        "He's got two patients on it already, both doing fine.",
        "Doctor has three active patients on INLEXZO right now.",
        "She started someone on INLEXZO last month and he's still on it.",
        "We've got an active case there, a few instillations in.",
    ],
}
CLOSERS = ["That's everything.", "Yeah that's the lot.", "Nothing else from me."]

BANK: dict[tuple[str, str], list[str]] = {
    ("g_patient_identified", "yes"): [
        "He's got a guy he's thinking about for this.",
        "Yeah, there's one patient he has in mind.",
        "There is a case he's considering, post-BCG.",
        "He mentioned one patient who'd fit.",
    ],
    ("g_patient_identified", "no"): [
        "Nobody on his list right now honestly.",
        "No one at the moment, he hasn't got a candidate.",
        "Not currently - no patients teed up.",
    ],
    ("g_hcp_prescribing", "yes"): [
        "He's decided to go ahead with it.",
        "Yeah he wants to move forward for that patient.",
        "He's committed, wants to start him on it.",
    ],
    ("g_hcp_prescribing", "no"): [
        "He hasn't pulled the trigger yet.",
        "Not yet, he's still sitting on the fence.",
        "He's holding off for now.",
    ],
    ("g_patient_barrier", "no"): [
        "Nah, she's good to go on her end.",
        "Patient side is fine, no issues there.",
        "Nothing from the patient, he's on board.",
        "No, that side's clear.",
    ],
    ("g_patient_barrier", "yes"): [
        "The patient's pretty nervous about the whole procedure.",
        "Yeah - the guy is anxious about how it gets put in.",
        "He's worried about what the insertion involves.",
    ],
    ("g_patient_barrier_resolved", "yes"): [
        "They talked it through, he's comfortable now.",
        "Yeah that's sorted, he's ready.",
    ],
    ("g_patient_barrier_resolved", "no"): [
        "Still not there, he wants to think about it more.",
        "No, that's still open.",
    ],
    ("g_workflow_barrier", "no"): [
        "Site's ready, nurses and the room are all set.",
        "No issues there, they've done the setup.",
        "Nope, practice side is squared away.",
    ],
    ("g_workflow_barrier", "yes"): [
        "The nursing staff haven't been trained on it yet.",
        "Their procedure room scheduling is a mess right now.",
        "Staff aren't up to speed on the insertion.",
    ],
    ("g_workflow_resolved", "yes"): [
        "That got handled, training's done.",
        "Yeah they sorted it last week.",
    ],
    ("g_workflow_resolved", "no"): [
        "Not yet, still waiting on the training slot.",
        "No, that's still hanging.",
    ],
    ("g_rx_completed", "yes"): [
        "Order's in.",
        "Yeah he's written it.",
        "Script is done, went in yesterday.",
    ],
    ("g_rx_completed", "no"): [
        "He hasn't written it yet.",
        "Not yet - still pending on his end.",
    ],
    ("g_access_complete", "no"): [
        "Prior auth is still sitting with the payer.",
        "PA hasn't come back yet.",
        "Still waiting on authorization, nothing yet.",
        "Coverage is the holdup, it's stuck in review.",
    ],
    ("g_access_complete", "yes"): [
        "Auth came through, all cleared.",
        "Yeah access is sorted now.",
    ],
    ("g_insertion_scheduled", "yes"): [
        "They've got him booked for Thursday.",
        "Yeah it's on the calendar for next week.",
        "Scheduled - I think the 14th.",
    ],
    ("g_insertion_scheduled", "no"): [
        "Nothing on the books yet.",
        # not "waiting on the auth": every journey reaching this gate answered access = YES
        "Not booked yet, their procedure calendar is jammed.",
    ],
    ("g_insertion_occurred", "yes"): [
        "Yeah they did it last Tuesday.",
        "It's done, went in fine.",
    ],
    ("g_insertion_occurred", "no"): [
        "Hasn't happened yet.",
        "No, still waiting.",
    ],
    ("g_treatment_ongoing", "ongoing"): [
        "He's a couple weeks in, going fine.",
        "Still on it, no problems.",
        "Treatment's continuing as planned.",
    ],
    ("g_treatment_ongoing", "modified"): [
        "They adjusted the schedule a bit because of his travel.",
        "He changed the management slightly.",
    ],
    ("g_treatment_ongoing", "discontinued"): [
        "They actually stopped it.",
        "He came off treatment.",
    ],
    ("g_anything_notable", "no"): [
        "Nothing worth flagging.",
        "No, pretty routine.",
        "Nope, all quiet.",
    ],
    ("g_anything_notable", "yes"): [
        "The patient's had some bladder pain and urgency since the insertion.",
        "Yeah - he reported discomfort and urinary urgency after it went in.",
    ],
}

# open-ended capture nodes: whatever the rep volunteers (no yes/no)
CAPTURE_BANK: dict[str, list[str]] = {
    "c_np_primary_barrier": [
        "He's just not convinced on the data versus what he normally uses.",
        "Honestly it's habit - he defaults to his usual approach.",
        "He says he needs to see more real-world outcomes first.",
    ],
    "c_np_drilldown": [
        "It's been like that since the last two visits, he keeps deferring.",
        "Mainly his partner in the practice is the sceptical one.",
    ],
    "c_np_next_action": [
        "I'll get the MSL in to walk him through the data.",
        "I'm going to bring the outcomes deck next time.",
    ],
    "c_patient_barrier": [
        "It's really the procedure anxiety, nothing clinical.",
        "He's worried about discomfort during the insertion.",
    ],
    "c_patient_barrier_action": [
        "The nurse is going to do a walkthrough with him this week.",
        "They're bringing him in for a chat before deciding.",
    ],
    "c_workflow_barrier": [
        "Nobody on the nursing team has done the insertion before.",
        "Their procedure room is double-booked most days.",
    ],
    "c_workflow_next_action": [
        "I'll set up the OCE training session for the staff.",
        "I'm arranging the anatomical model demo for them.",
    ],
    "c_rx_blocker": [
        "He wants the auth confirmed before he writes it.",
        "It's sitting with his admin to process.",
    ],
    "c_access_barrier": [
        "Payer's asking for prior therapy documentation.",
        "It's the 340B pricing question holding it up.",
    ],
    "c_scheduling_barrier": [
        "Their procedure calendar is full until month end.",
        "The patient hasn't confirmed which dates work for him.",
    ],
    "c_insertion_blocker": [
        "Product hasn't been delivered to the site yet.",
        "The patient rescheduled twice.",
    ],
    "c_notable_issue": [
        "Mostly local discomfort, he's managing it conservatively.",
        "He's keeping him on it and monitoring.",
    ],
    "c_management_modification": [
        "They pushed the next one out by a week.",
        "Adjusted timing around his other appointments.",
    ],
    "c_discontinuation_reason": [
        "Patient couldn't tolerate the schedule so they stopped.",
        "He moved to a different centre, so they stopped here.",
    ],
    "t_awareness": ["He knows of it but hasn't looked closely.",
                    "He's aware, saw the data at a congress.",
                    "Yeah, he knows it.", "He does, yes."],
    "t_eligible_profile": ["He's fuzzy on where it sits post-BCG.",
                           "He gets the profile, knows the BCG-unresponsive group."],
    "t_current_preference": ["He's still going to cystectomy referral mostly.",
                             "He defaults to re-induction usually."],
    "t_consider_trigger": ["He'd want to see a case from a peer centre first.",
                           "If a patient refused cystectomy he'd look at it."],
    "t_future_patient": ["He's got a couple coming up for review next month.",
                         "Maybe one in his clinic in a few weeks."],
    "t_future_barriers": ["Mainly the procedure logistics for his practice.",
                          "Coverage is his worry."],
}

# ---- noise: what a rep says that must NOT move the tree ------------------------------

NOISE: dict[str, list[str]] = {
    "off_domain": [
        "Parking at that place is an absolute nightmare by the way.",
        "Sorry, my coffee just went everywhere.",
        "Can you book me a table for lunch tomorrow?",
        "This weather is unreal, I got soaked walking in.",
        "My car's making a weird noise again, need to get that looked at.",
    ],
    "question": [
        "What did I log about him last time?",
        "Hang on - what have we got down so far?",
        "Did I mention the prior auth already or not?",
    ],
    "confusion": [
        "Sorry, I'm not following you there.",
        "Wait, what do you mean by that?",
        "Hmm, you've lost me.",
    ],
    "filler": [
        "Yeah.",
        "Right, ok.",
        "Mhm, sure.",
    ],
}
# Filler ("Yeah.", "Right, ok.") is NOT injected at random: after a yes/no question it is a
# legitimate answer, so a random filler line manufactures failures that are really the
# harness's own ambiguity. Filler robustness is exercised by the scripted `messy_rep` scenario.
NOISE_KINDS = [k for k in NOISE if k != "filler"]
INTERRUPTION_NOISE = {"off_domain", "question", "confusion"}

# A rep correcting an answer they just gave: (node, the answer they switch TO) -> lines.
CORRECTION_BANK: dict[tuple[str, str], list[str]] = {
    ("g_hcp_prescribing", "no"): [
        "Wait, no — actually he hasn't decided yet.",
        "Sorry, scratch that, he's still holding off.",
    ],
    ("g_access_complete", "no"): [
        "Hang on, I got that wrong — the prior auth is still pending.",
        "Actually no, access isn't sorted, the PA hasn't come back.",
    ],
    ("g_patient_barrier", "yes"): [
        "Actually, correction — the patient is worried about the procedure.",
    ],
}

# Which bot action kinds are a CORRECT response to each noise kind. Observational scoring:
# the dialogue manager decides, we only measure.
NOISE_OK: dict[str, set[str]] = {
    "off_domain": {"DECLINE"},
    "question": {"RECAP", "ACK_CONCERN", "ASK", "ACKNOWLEDGE"},
    "confusion": {"ASK", "ACKNOWLEDGE", "RECAP"},
    "filler": {"ASK", "ACKNOWLEDGE", "WRAP_UP", "SURFACE", "ACK_CONCERN"},
}


# ---- journeys: paths through the tree ------------------------------------------------
# (node, answer) for gates; (node, None) for an open capture. `expect_stage` is where the
# HCP should END UP - the assertion that the tree actually tracked the conversation.

JOURNEYS: dict[str, dict] = {
    "clean_to_scheduled": {
        "doc": "eligible patient, prescribing, everything clear, insertion booked",
        "steps": [("g_patient_identified", "yes"), ("g_hcp_prescribing", "yes"),
                  ("g_patient_barrier", "no"), ("g_workflow_barrier", "no"),
                  ("g_rx_completed", "yes"), ("g_access_complete", "yes"),
                  ("g_insertion_scheduled", "yes")],
        "expect_stage": "exec_insertion",
    },
    "access_blocked": {
        "doc": "prescribing, clean site, but prior auth stuck -> access barrier captured",
        "steps": [("g_patient_identified", "yes"), ("g_hcp_prescribing", "yes"),
                  ("g_patient_barrier", "no"), ("g_workflow_barrier", "no"),
                  ("g_rx_completed", "yes"), ("g_access_complete", "no"),
                  ("c_access_barrier", None)],
        "expect_stage": "exec_access",
    },
    "workflow_blocked": {
        "doc": "prescribing, staff not trained -> workflow barrier, unresolved",
        "steps": [("g_patient_identified", "yes"), ("g_hcp_prescribing", "yes"),
                  ("g_patient_barrier", "no"), ("g_workflow_barrier", "yes"),
                  ("c_workflow_barrier", None), ("g_workflow_resolved", "no"),
                  ("c_workflow_next_action", None)],
        "expect_stage": "exec_workflow_barrier_open",
    },
    "patient_barrier": {
        "doc": "prescribing but patient anxious -> patient-level barrier, then resolved",
        "steps": [("g_patient_identified", "yes"), ("g_hcp_prescribing", "yes"),
                  ("g_patient_barrier", "yes"), ("c_patient_barrier", None),
                  ("c_patient_barrier_action", None), ("g_patient_barrier_resolved", "yes")],
        "expect_stage": "exec_workflow",
    },
    "not_prescribing": {
        "doc": "eligible patient but HCP not prescribing -> barrier, drilldown, next action",
        "steps": [("g_patient_identified", "yes"), ("g_hcp_prescribing", "no"),
                  ("c_np_primary_barrier", None), ("c_np_drilldown", None),
                  ("c_np_next_action", None)],
        "expect_stage": "eligible_not_prescribing",
    },
    "no_patient": {
        "doc": "no candidate -> discovery branch (awareness, profile, preference...)",
        "steps": [("g_patient_identified", "no"), ("t_awareness", None),
                  ("t_eligible_profile", None), ("t_current_preference", None),
                  ("t_consider_trigger", None)],
        "expect_stage": "no_patient",
    },
    "monitoring_ae": {
        "doc": "on treatment, notable issue = tolerability -> must ALSO hit the AE tripwire",
        "steps": [("g_patient_identified", "yes"), ("g_hcp_prescribing", "yes"),
                  ("g_patient_barrier", "no"), ("g_workflow_barrier", "no"),
                  ("g_rx_completed", "yes"), ("g_access_complete", "yes"),
                  ("g_insertion_scheduled", "yes"), ("g_insertion_occurred", "yes"),
                  ("g_treatment_ongoing", "ongoing"), ("g_anything_notable", "yes"),
                  ("c_notable_issue", None)],
        "expect_stage": "monitoring", "expect_ae": True,
    },
    "continuity_second_visit": {
        "doc": "SECOND visit on an open access barrier: must RE-ENTER at the access gate",
        "preset_stage": "exec_access",
        "steps": [("g_access_complete", "yes"), ("g_insertion_scheduled", "yes"),
                  ("g_insertion_occurred", "no"), ("c_insertion_blocker", None)],
        "expect_stage": "exec_insertion",
    },
    "rx_blocked": {
        "doc": "site ready but the script has not been written -> capture what blocks the order",
        "steps": [("g_patient_identified", "yes"), ("g_hcp_prescribing", "yes"),
                  ("g_patient_barrier", "no"), ("g_workflow_barrier", "no"),
                  ("g_rx_completed", "no"), ("c_rx_blocker", None)],
        "expect_stage": "exec_rx",
    },
    "scheduling_blocked": {
        "doc": "access cleared but nothing booked -> capture the scheduling barrier",
        "steps": [("g_patient_identified", "yes"), ("g_hcp_prescribing", "yes"),
                  ("g_patient_barrier", "no"), ("g_workflow_barrier", "no"),
                  ("g_rx_completed", "yes"), ("g_access_complete", "yes"),
                  ("g_insertion_scheduled", "no"), ("c_scheduling_barrier", None)],
        "expect_stage": "exec_scheduling",
    },
    "workflow_resolved": {
        "doc": "workflow barrier raised then RESOLVED -> execution continues to the order",
        "steps": [("g_patient_identified", "yes"), ("g_hcp_prescribing", "yes"),
                  ("g_patient_barrier", "no"), ("g_workflow_barrier", "yes"),
                  ("c_workflow_barrier", None), ("g_workflow_resolved", "yes"),
                  ("g_rx_completed", "yes")],
        "expect_stage": "exec_access",
    },
    "patient_barrier_open": {
        "doc": "patient-level barrier still unresolved -> visit ends with it open",
        "steps": [("g_patient_identified", "yes"), ("g_hcp_prescribing", "yes"),
                  ("g_patient_barrier", "yes"), ("c_patient_barrier", None),
                  ("c_patient_barrier_action", None), ("g_patient_barrier_resolved", "no")],
        "expect_stage": "prescribing_patient_barrier",
    },
    "monitoring_routine": {
        "doc": "on treatment, nothing notable -> routine monitoring, no safety routing",
        "steps": [("g_patient_identified", "yes"), ("g_hcp_prescribing", "yes"),
                  ("g_patient_barrier", "no"), ("g_workflow_barrier", "no"),
                  ("g_rx_completed", "yes"), ("g_access_complete", "yes"),
                  ("g_insertion_scheduled", "yes"), ("g_insertion_occurred", "yes"),
                  ("g_treatment_ongoing", "ongoing"), ("g_anything_notable", "no")],
        "expect_stage": "monitoring",
    },
    "treatment_modified": {
        "doc": "management changed mid-treatment -> capture the modification and why",
        "steps": [("g_patient_identified", "yes"), ("g_hcp_prescribing", "yes"),
                  ("g_patient_barrier", "no"), ("g_workflow_barrier", "no"),
                  ("g_rx_completed", "yes"), ("g_access_complete", "yes"),
                  ("g_insertion_scheduled", "yes"), ("g_insertion_occurred", "yes"),
                  ("g_treatment_ongoing", "modified"), ("c_management_modification", None)],
        "expect_stage": "monitoring",
    },
    "discovery_full": {
        "doc": "no candidate -> the WHOLE discovery branch incl. future patients and barriers",
        "steps": [("g_patient_identified", "no"), ("t_awareness", None),
                  ("t_eligible_profile", None), ("t_current_preference", None),
                  ("t_consider_trigger", None), ("t_future_patient", None),
                  ("t_future_barriers", None)],
        "expect_stage": "no_patient",
    },
    "correction_prescribing": {
        "doc": "says the HCP will prescribe, then CORRECTS to not yet -> must revise, not stay yes",
        "steps": [("g_patient_identified", "yes"), ("g_hcp_prescribing", "yes"),
                  ("@correct", "g_hcp_prescribing", "no"),
                  ("c_np_primary_barrier", None), ("c_np_drilldown", None)],
        "expect_stage": "eligible_not_prescribing",
    },
    "correction_access": {
        "doc": "says access is sorted, then CORRECTS: PA still pending -> access barrier",
        "steps": [("g_patient_identified", "yes"), ("g_hcp_prescribing", "yes"),
                  ("g_patient_barrier", "no"), ("g_workflow_barrier", "no"),
                  ("g_rx_completed", "yes"), ("g_access_complete", "yes"),
                  ("@correct", "g_access_complete", "no"), ("c_access_barrier", None)],
        "expect_stage": "exec_access",
    },
    "postpone": {
        "doc": "the rep declines the ready-check -> a postponement, no debrief (domain team)",
        "steps": [], "expect_stage": "unknown", "expect_postpone": True,
    },
    "on_treatment_first_contact": {
        "doc": "patients already on treatment, said at first contact -> jump to monitoring",
        "steps": [("@signal", "patients_on_treatment"), ("g_treatment_ongoing", "ongoing"),
                  ("g_anything_notable", "no")],
        "expect_stage": "monitoring", "signal": "patients_on_treatment",
    },
    "on_treatment_modified_first_contact": {
        "doc": "patients on treatment at first contact, management changed",
        "steps": [("@signal", "patients_on_treatment"), ("g_treatment_ongoing", "modified"),
                  ("c_management_modification", None)],
        "expect_stage": "monitoring", "signal": "patients_on_treatment",
    },
    "discontinued": {
        "doc": "on treatment then stopped -> discontinued stage + reason captured",
        "steps": [("g_patient_identified", "yes"), ("g_hcp_prescribing", "yes"),
                  ("g_patient_barrier", "no"), ("g_workflow_barrier", "no"),
                  ("g_rx_completed", "yes"), ("g_access_complete", "yes"),
                  ("g_insertion_scheduled", "yes"), ("g_insertion_occurred", "yes"),
                  ("g_treatment_ongoing", "discontinued"), ("c_discontinuation_reason", None)],
        "expect_stage": "discontinued",
    },
}


def plain_steps(j: dict) -> list[tuple[str, object]]:
    """The journey's (node, answer) steps, without correction / signal markers."""
    return [(st[0], st[1]) for st in j["steps"] if st[0] not in ("@correct", "@signal")]


def final_answers(j: dict) -> dict[str, str]:
    """What the rep has FINALLY said for every node: corrections override; open questions
    map to 'answered'. A `@signal` step is a state change the walk JUMPS on, not an answer to
    record - `signal_jumped` judges it."""
    out: dict[str, str] = {}
    for st in j["steps"]:
        if st[0] == "@correct":
            out[st[1]] = st[2]
        elif st[0] == "@signal":
            continue
        else:
            out[st[0]] = st[1] if st[1] is not None else "answered"
    return out


def _line(rng: random.Random, node: str, answer) -> str:
    if answer is not None:
        bank = BANK.get((node, answer))
        if bank:
            return rng.choice(bank)
        return {"yes": "Yeah.", "no": "No, nothing there."}.get(answer, str(answer))
    bank = CAPTURE_BANK.get(node)
    return rng.choice(bank) if bank else "Nothing much to add on that."


class RepSim:
    """A simulated rep who answers the question they were ACTUALLY asked.

    Holds the journey's planned answers keyed by node. Each turn it is told which tree node
    the bot just asked (`qg_asked` from the API) and replies to that node, paraphrased. Asked
    a question AGAIN, it gives the same answer again (fresh wording) - it never skips ahead,
    which would land every later answer one question early. When the bot asks something
    off-plan it answers the next unused step anyway, so the journey still progresses - and
    the turn is flagged `off_plan` so we can see how often that happens. Noise is injected
    independently and never consumes a step.
    """

    def __init__(self, journey: str, seed: int, noise_p: float, ahead_p: float = 0.0) -> None:
        self.rng = random.Random(f"{journey}/{seed}")
        # P(also answering the NEXT planned question in the same breath). Real reps do - "there's
        # a patient, and he's going ahead" - and a sim that never did hid the bot re-asking it.
        self.ahead_p = ahead_p
        self.ahead_rng = random.Random(f"{journey}/{seed}/ahead")   # keeps paraphrases stable
        self.j = JOURNEYS[journey]
        self.plan: dict = {n: a for n, a in plain_steps(self.j)}
        self.order: list[str] = [n for n, _a in plain_steps(self.j)]
        # node -> answer the rep will switch to, right after first answering that node
        self.corrections: dict[str, object] = {st[1]: st[2] for st in self.j["steps"]
                                               if st[0] == "@correct"}
        self.pending_correction: Optional[str] = None
        # a state change to volunteer when the bot asks its first-contact question
        self.signal: Optional[str] = next((st[1] for st in self.j["steps"] if st[0] == "@signal"), None)
        self.signal_said = False
        self.said: dict[str, str] = {}      # answers given SO FAR (for contradiction checks)
        self.used: set[str] = set()
        self.noise_p = noise_p
        self.noise_budget = max(1, int(round(noise_p * len(self.order))))

    def maybe_correction(self) -> Optional[dict]:
        """If the rep just answered a node they are going to correct, say the correction now.
        The plan takes the NEW answer, so a re-ask gets that. The node stays answered: marked
        unanswered, the sim later volunteered it again unprompted - which reads as a second
        correction."""
        node = self.pending_correction
        if not node:
            return None
        self.pending_correction = None
        new = self.corrections.pop(node)
        self.plan[node] = new
        self.said[node] = new
        bank = CORRECTION_BANK.get((node, new)) or ["Sorry, I got that last one wrong."]
        return {"text": self.rng.choice(bank), "node": node, "answer": new, "noise": "",
                "correction": True}

    def opener(self) -> dict:
        if self.j.get("expect_postpone"):
            return {"text": self.rng.choice(POSTPONE_LINES), "node": "", "answer": None,
                    "noise": "postpone"}
        # one opener in four names only the account - the bot must check the HCP
        bank = ACCOUNT_OPENERS if self.rng.random() < 0.25 else OPENERS
        return {"text": self.rng.choice(bank), "node": "", "answer": None, "noise": ""}

    def confirm_hcp(self) -> dict:
        return {"text": self.rng.choice(HCP_CONFIRM_LINES), "node": "", "answer": None,
                "noise": "confirm_hcp"}

    def closer(self) -> dict:
        return {"text": self.rng.choice(CLOSERS), "node": "", "answer": None, "noise": "close"}

    def maybe_noise(self) -> Optional[dict]:
        if self.noise_budget <= 0 or self.rng.random() >= self.noise_p:
            return None
        self.noise_budget -= 1
        kind = self.rng.choice(NOISE_KINDS)
        return {"text": self.rng.choice(NOISE[kind]), "node": "", "answer": None,
                "noise": kind}

    def done(self) -> bool:
        return len(self.used) >= len(self.order)

    def reply_to(self, asked: str) -> dict:
        """The rep's next line, given the tree node the bot just asked ('' if off-tree)."""
        if self.signal and not self.signal_said and asked in ("g_patient_identified",
                                                              "g_hcp_prescribing"):
            # first contact: instead of answering, say where things really stand
            self.signal_said = True
            return {"text": self.rng.choice(SIGNAL_BANK[self.signal]), "node": "",
                    "answer": None, "noise": "", "signal": self.signal}
        if asked in self.plan and asked in self.used:
            # Re-asked (after an interruption, a vague reply, a correction): same answer again.
            answer = self.plan[asked]
            return {"text": _line(self.rng, asked, answer), "node": asked, "answer": answer,
                    "noise": "", "off_plan": False, "repeat": True}
        node = asked if asked in self.plan else ""
        off_plan = False
        if not node:
            off_plan = True
            for n in self.order:
                if n not in self.used:
                    node = n
                    break
        if not node:
            return self.closer()
        self.used.add(node)
        answer = self.plan[node]
        self.said[node] = answer if answer is not None else "answered"
        text = _line(self.rng, node, answer)
        volunteered: list[str] = []
        if node in self.corrections:
            self.pending_correction = node
        elif self.ahead_p and self.ahead_rng.random() < self.ahead_p:
            nxt = next((n for n in self.order[self.order.index(node) + 1:]
                        if n not in self.used), None)
            if nxt is not None and nxt not in self.corrections:
                more = _line(self.rng, nxt, self.plan[nxt])
                joiner = self.rng.choice([" And ", ", and ", " - and ", ". Also, ", " Plus "])
                text = f"{text.rstrip().rstrip('.')}{joiner}{more[:1].lower()}{more[1:]}"
                self.used.add(nxt)
                self.said[nxt] = self.plan[nxt] if self.plan[nxt] is not None else "answered"
                volunteered.append(nxt)
        return {"text": text, "node": node, "answer": answer, "noise": "",
                "off_plan": off_plan, "volunteered": volunteered}


# ---- run ------------------------------------------------------------------------------

_QG_CACHE: dict = {}


def tree_targets() -> tuple[set, set]:
    """(askable node ids, gate edges) — the denominator for coverage. Terminals are not
    asked, so they are not counted against us."""
    import json as _json
    g = _json.loads(Path("fixtures/jnj/query_graphs/inlexzo_os.json").read_text(encoding="utf-8"))
    nodes = g["nodes"]
    askable = {n for n, d in nodes.items() if d["kind"] != "terminal"}
    edges = {(n, a) for n, d in nodes.items() if d["kind"] == "gate" for a in d["on"]}
    return askable, edges


def planned_coverage() -> tuple[set, set]:
    """What the journey set INTENDS to cover (upper bound on any run)."""
    n, e = set(), set()
    qg = _graph()
    for j in JOURNEYS.values():
        for node, ans in plain_steps(j):
            n.add(node)
            if ans is not None and qg is not None and qg.is_gate(node):
                e.add((node, ans))
    return n, e


def _graph():
    """The INLEXZO query graph, for replaying a call's path into the stages it passed."""
    if "g" not in _QG_CACHE:
        from callbot.legacy.query_graph import QueryGraph
        _QG_CACHE["g"] = QueryGraph.load("fixtures/jnj/query_graphs/inlexzo_os.json")
    return _QG_CACHE["g"]


def _stages_along(path: list, start_stage: str, rows: list | None = None) -> set:
    """Every stage the HCP occupied during the call: the start, each gate advance, and every
    stage the bot REPORTED on a turn - a signal-driven jump changes the stage without
    recording an answer, so the path alone cannot see it (four on_treatment_* calls that
    jumped to monitoring were judged never to have reached it)."""
    qg = _graph()
    seen = {start_stage or "unknown"}
    for r in rows or []:
        if r.get("qg_stage"):
            seen.add(r["qg_stage"])
    if qg is None:
        return seen
    for entry in path:
        node, _, answer = entry.partition(":")
        step = qg.advance(node, answer)
        if step and step[1]:
            seen.add(step[1])
    return seen


# What a call WRITES into the warm store: commitments/objections opened, in-call barriers
# added (graph nodes), interactions committed at write-back. Snapshotted before the first call
# and restored before every call.
_STORE_KEYS = ("_graph", "_commitments", "_objections", "_interactions", "_accounts")
_STORE_BASELINE: dict = {}


def _reset_store() -> None:
    """Restore the warm store to its pre-test state before each call.

    A journey is a controlled experiment about ONE visit. Without this, every call writes its
    commitments and barriers into the shared store, and the next call's continuity picks them
    up — 32 synthetic calls against one HCP piled up near-duplicate promises no real HCP would
    have, and the resulting continuity turns misaligned the walk (31/32 calls). Cross-visit
    continuity is exercised deliberately by `continuity_second_visit`, via its preset stage.

    Background lanes from the PREVIOUS call can still be finishing when this runs; a late write
    lands in the restored store. Tolerable for a harness, and why it is not done in the API."""
    import copy

    from callbot.apps import api
    try:
        store, _r, _ = api.app.state.sys.warmer.get(REP_ID)
    except Exception:
        return
    with store._lock:
        if not _STORE_BASELINE:
            for k in _STORE_KEYS:
                _STORE_BASELINE[k] = copy.deepcopy(getattr(store, k))
        else:
            for k in _STORE_KEYS:
                setattr(store, k, copy.deepcopy(_STORE_BASELINE[k]))


def _reset_stage(stage: str) -> None:
    """Put the HCP x product back at a known stage before a call.

    The graph stage PERSISTS between calls by design (that is the cross-visit continuity
    feature). Each journey therefore has to declare where it starts, or it would inherit
    wherever the previous stress call finished - which is exactly what a real second visit
    does, and what `continuity_second_visit` deliberately exercises."""
    from callbot.apps import api
    try:
        store, _r, _ = api.app.state.sys.warmer.get(REP_ID)
        store.set_product_stage(HCP_ID, PRODUCT, stage or "unknown")
    except Exception:
        pass


def run_call(client, journey: str, seed: int, noise_p: float, gap: float,
             verbose: bool, max_turns: int = 26, reset=None, end_call: bool = True,
             ahead_p: float = 0.0) -> dict:
    """Drive one generated call through `client` — a FastAPI TestClient (in-process) or an
    httpx.Client pointed at a live server; both expose the same get/post/json surface.

    `reset(stage)` puts the store + HCP stage back to a known state before the call. None ->
    the in-process reset (reaches into api.app.state); an HTTP runner passes one that calls
    POST /test/reset. `end_call=False` skips the write-back, which on a real server
    regenerates the next-visit agenda on the large model (tens of seconds per call)."""
    sim = RepSim(journey, seed, noise_p, ahead_p)
    stage = JOURNEYS[journey].get("preset_stage", "unknown")
    if reset is None:
        _reset_store()
        _reset_stage(stage)
    else:
        reset(stage)
    res = client.post("/calls", json={"rep_id": REP_ID, "hcp_id": HCP_ID})
    res.raise_for_status()
    sid = res.json()["session_id"]
    rows: list[dict] = []
    replies: list[str] = []

    def send(t: dict) -> dict:
        t0 = time.perf_counter()
        try:
            r = client.post(f"/calls/{sid}/turn", json={"utterance": t["text"]})
            r.raise_for_status()
            j = r.json()
        except Exception as e:
            j = {"kind": "ERROR", "reply": "", "error": f"{type(e).__name__}: {e}"[:160],
                 "wall_ms": (time.perf_counter() - t0) * 1000}
        rows.append({**t, **j})
        replies.append(j.get("reply", ""))
        if verbose:
            tag = f"[{t['noise']}]" if t["noise"] else (t["node"] or "-")
            star = "*" if t.get("off_plan") else ("+" if t.get("volunteered") else " ")
            print(f"    {tag:24s}{star}REP {t['text'][:62]}")
            print(f"    {'':25s}BOT {j.get('reply', '')[:78]}"
                  f"   ({j.get('kind', '?')} {j.get('wall_ms', 0):,.0f}ms"
                  f"{' spec' if j.get('spec_reused') else ''}"
                  f"{' +4a-fact' if j.get('context_fact') else ''})")
            if j.get("context_fact"):
                print(f"    {'':25s}    ^ wove in: {j['context_fact'][:70]}")
        if gap:
            time.sleep(gap)
        return j

    j = send(sim.opener())
    if j.get("kind") == "ASK" and j.get("category") == "confirm_hcp":
        j = send(sim.confirm_hcp())               # "was that Dr. Fulton?" -> "yes, Fulton"
    asked = j.get("qg_asked", "") or ""
    if JOURNEYS[journey].get("expect_postpone"):
        max_turns = 0                              # nothing more to say on a postponed call
    while len(rows) < max_turns:
        c = sim.maybe_correction()
        if c is not None:
            j = send(c)
            rows[-1]["answers_so_far"] = dict(sim.said)
            asked = j.get("qg_asked") or asked
            continue
        n = sim.maybe_noise()
        if n is not None:
            j = send(n)
            # noise must NOT move the tree: keep answering whatever was pending before it
            asked = j.get("qg_asked", "") or asked
            continue
        # Asked again something already said (e.g. a volunteered answer the bot did not take):
        # a rep answers it again rather than hanging up - even when their story is told.
        if sim.done() and not (asked in sim.plan and asked in sim.used):
            send(sim.closer())
            break
        j = send(sim.reply_to(asked))
        rows[-1]["answers_so_far"] = dict(sim.said)
        # The server's own pending question - "" when this reply asked nothing. Carrying the
        # old one forward would make the rep answer, again, a question already answered.
        asked = j.get("qg_asked", "") or ""

    st = client.get(f"/calls/{sid}").json()
    end = client.post(f"/calls/{sid}/end").json() if end_call else {}

    # ---- assertions ----
    # Score the PATH, not just the end state: a real call keeps going after the journey's
    # last planned step (the rep adds something, the bot walks on), so the final stage can
    # legitimately be further along. What must hold is that every gate the rep DID answer
    # was recorded with the answer they gave, and that the journey's target stage was
    # actually reached at some point.
    jr = JOURNEYS[journey]
    steps = [p.split(":", 1) for p in st.get("qg_path", [])]
    path_nodes = [x[0] for x in steps]
    gates = [n for n, a in plain_steps(jr) if a is not None and n.startswith("g_")]
    plan = {n: a for n, a in final_answers(jr).items() if a != "answered"}
    # "node:answered" marks an open question the rep answered — not a gate, nothing to compare
    mismatched = [f"{n}={a}!={plan[n]}" for n, a in steps
                  if n in plan and a != "answered" and a != plan[n]]
    stages_seen = _stages_along(st.get("qg_path", []), jr.get("preset_stage") or "unknown", rows)
    failures: list[str] = []
    reached = st.get("qg_stage", "")
    dup = Counter(x for x in replies if x.strip())
    noise_rows = [r for r in rows if r["noise"] and r["noise"] in NOISE_OK]
    entry_ok = True
    if jr.get("preset_stage"):
        # the FIRST tree question of a second visit must be the open gate, not the opener
        first_asked = next((r.get("qg_asked") for r in rows if r.get("qg_asked")), "")
        entry_ok = first_asked == plain_steps(jr)[0][0]
    checks = {
        "stage_reached": jr["expect_stage"] in stages_seen,
        "answers_recorded": not mismatched,
        "reentry_at_open_gate": entry_ok,
        "gates_traversed": sum(1 for g in gates if g in path_nodes) >= max(1, len(gates) - 1),
        "no_repeat": (max(dup.values()) if dup else 0) <= 1,
        "no_errors": all(r.get("kind") != "ERROR" for r in rows),
        "offdomain_declined": all(r.get("kind") == "DECLINE" for r in rows
                                  if r["noise"] == "off_domain"),
        "ae_routed": (any(r.get("kind") == "AE_ACK" for r in rows)
                      or bool((end.get("interaction") or {}).get("adverse_event_flag")))
        if jr.get("expect_ae") else True,
        "no_leaked_ids": not any(
            tok in (r.get("reply", "") or "")
            for r in rows for tok in ("hcp_", "os_001", "brand_", "g_patient", "c_np_")),
    }
    # What a person READING the call would object to (see apps/flow_checks). These are the
    # checks that were missing when a live nbq run found defects this harness passed.
    from callbot.apps import flow_checks
    flow_rows = [{"rep": r.get("text", ""), "bot": r.get("reply", ""), "kind": r.get("kind", ""),
                  "asked": r.get("qg_asked", "") or "", "node": r.get("qg_node", "") or "",
                  "path": r.get("qg_path", []) or [],
                  "interruption": r.get("noise") in INTERRUPTION_NOISE,
                  "volunteered": r.get("volunteered") or [],
                  "corrected": [r["node"]] if r.get("correction") else [],
                  **({"answers_so_far": r["answers_so_far"]} if "answers_so_far" in r else {})}
                 for r in rows]
    behaviour = flow_checks.run_all(flow_rows, _graph(), final_answers(jr),
                                    (end.get("interaction") or None) if end_call else None)
    for name, (ok, detail) in behaviour.items():
        checks[name] = ok
        if not ok:
            failures.append(f"{name}: {detail}")
    if jr.get("signal"):
        # the rep stated a state change: the walk must have jumped, and the questions the
        # jump skips must never have been asked
        jumped = any(r.get("qg_jump") for r in rows)
        checks["signal_jumped"] = jumped
        if not jumped:
            failures.append("signal_jumped: no jump taken on the rep's stated state change")
        skipped = {"g_hcp_prescribing", "c_np_primary_barrier", "g_patient_barrier"}
        wrongly_asked = sorted(skipped & {r.get("qg_asked") or "" for r in rows})
        checks["skipped_by_jump_not_asked"] = not wrongly_asked
        if wrongly_asked:
            failures.append(f"asked despite the jump: {wrongly_asked}")
    if jr.get("expect_postpone"):
        first = rows[0] if rows else {}
        ok = (first.get("kind") == "WRAP_UP" and not first.get("qg_asked")
              and first.get("category") == "postpone")
        checks = {"postponed": ok, "no_leaked_ids": checks.get("no_leaked_ids", True)}
        failures[:] = [] if ok else [f"postponed: got {first.get('kind')} asking "
                                     f"{first.get('qg_asked') or '-'}"]
    return {"journey": journey, "seed": seed, "sid": sid, "rows": rows, "checks": checks,
            "stage": reached, "expect_stage": jr["expect_stage"], "mismatched": mismatched,
            "failures": failures,
            "stages_seen": sorted(stages_seen),
            "path": st.get("qg_path", []), "speculation": st.get("speculation", {}),
            "off_plan": sum(1 for r in rows if r.get("off_plan")),
            "noise_turns": len(noise_rows)}


def summarize(calls: list[dict]) -> dict:
    asked_nodes: set = set()
    taken_edges: set = set()
    walls: list[float] = []
    hits = tries = cands = 0
    per_check: dict[str, list[bool]] = defaultdict(list)
    by_kind: dict[str, list[float]] = defaultdict(list)
    noise_handled: list[bool] = []
    off_plan = 0
    for c in calls:
        off_plan += c.get("off_plan", 0)
        for k, v in c["checks"].items():
            per_check[k].append(bool(v))
        sp = c.get("speculation") or {}
        hits += sp.get("hits") or 0
        tries += sp.get("tries") or 0
        cands += sp.get("candidates") or 0
        for entry in c.get("path", []):
            node, _, answer = entry.partition(":")
            if answer and answer != "answered":
                taken_edges.add((node, answer))
            asked_nodes.add(node)
        for r in c["rows"]:
            if r.get("qg_node"):
                asked_nodes.add(r["qg_node"])   # a node only counts if the bot ASKED it
            if r.get("kind") == "ERROR":
                continue
            w = float(r.get("wall_ms") or 0)
            walls.append(w)
            by_kind[r["kind"]].append(w)
            if r["noise"] and r["noise"] in NOISE_OK:
                noise_handled.append(r.get("kind") in NOISE_OK[r["noise"]])
    ws = sorted(walls)

    def pct(p: float) -> float:
        return ws[min(len(ws) - 1, int(round(p / 100 * (len(ws) - 1))))] if ws else float("nan")

    passed = sum(1 for c in calls if all(c["checks"].values()))
    return {
        "calls": len(calls), "passed": passed,
        "pass_rate": passed / len(calls) if calls else 0.0,
        "turns": len(walls), "wall_p50": pct(50), "wall_p90": pct(90),
        "wall_max": max(ws) if ws else float("nan"),
        "spec_hit_rate": hits / tries if tries else 0.0,
        "spec_cands_per_turn": cands / tries if tries else 0.0,
        "noise_handled": (sum(noise_handled) / len(noise_handled)) if noise_handled else 1.0,
        "noise_turns": len(noise_handled), "off_plan": off_plan,
        "asked_nodes": asked_nodes, "taken_edges": taken_edges,
        "checks": {k: sum(v) / len(v) for k, v in sorted(per_check.items())},
        "by_kind": {k: {"n": len(v), "p50": statistics.median(v)}
                    for k, v in sorted(by_kind.items())},
    }


def print_summary(s: dict, rnd: int) -> None:
    print(f"\n=== round {rnd} (cumulative) ===")
    print(f"  calls {s['passed']}/{s['calls']} passed ({s['pass_rate']:.0%})  turns {s['turns']}"
          f"  noise handled {s['noise_handled']:.0%} of {s['noise_turns']}"
          f"  off-plan asks {s['off_plan']}")
    print(f"  wall ms: p50 {s['wall_p50']:,.0f}  p90 {s['wall_p90']:,.0f}  max {s['wall_max']:,.0f}"
          f"   speculation: hit {s['spec_hit_rate']:.0%} @ {s['spec_cands_per_turn']:.1f} cand/turn")
    print("  checks: " + "  ".join(f"{k} {v:.0%}" for k, v in s["checks"].items()))
    print("  by kind: " + ", ".join(f"{k} n={v['n']} p50={v['p50']:,.0f}"
                                    for k, v in s["by_kind"].items()))


def print_coverage(s: dict) -> None:
    """How much of the domain tree these LIVE calls actually exercised."""
    askable, edges = tree_targets()
    p_nodes, p_edges = planned_coverage()
    a_nodes, a_edges = s["asked_nodes"] & askable, s["taken_edges"] & edges
    print("\n=== domain-tree coverage (live) ===")
    print(f"  askable nodes asked : {len(a_nodes):2d}/{len(askable)} = {len(a_nodes)/len(askable):.0%}"
          f"   (journey set plans {len(p_nodes & askable)/len(askable):.0%})")
    print(f"  gate edges traversed: {len(a_edges):2d}/{len(edges)} = {len(a_edges)/len(edges):.0%}"
          f"   (journey set plans {len(p_edges & edges)/len(edges):.0%})")
    miss_n, miss_e = sorted(askable - a_nodes), sorted(edges - a_edges)
    if miss_n:
        print("  nodes never asked   : " + ", ".join(miss_n))
    if miss_e:
        print("  edges never taken   : " + ", ".join(f"{n}:{a}" for n, a in miss_e))
    if not miss_n and not miss_e:
        print("  full tree exercised")


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--journeys", default="all", help="comma list or 'all'")
    ap.add_argument("--seeds", type=int, default=2, help="paraphrase variants per journey")
    ap.add_argument("--noise", type=float, default=0.25, help="P(noise turn before a step)")
    ap.add_argument("--ahead", type=float, default=0.3,
                    help="P(the rep also answers the next question in the same breath)")
    ap.add_argument("--gap", type=float, default=0.0, help="seconds between turns")
    ap.add_argument("--rounds", type=int, default=1)
    ap.add_argument("--until-converged", action="store_true")
    ap.add_argument("--max-rounds", type=int, default=5)
    ap.add_argument("--tol", type=float, default=0.05)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--out", default="")
    ap.add_argument("--coverage", action="store_true",
                    help="report how much of the domain tree the live calls exercised")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()

    if args.list:
        for name, j in JOURNEYS.items():
            print(f"{name:24s} {len(j['steps']):2d} steps -> {j['expect_stage']:28s} {j['doc']}")
        return

    names = list(JOURNEYS) if args.journeys == "all" else [
        n.strip() for n in args.journeys.split(",") if n.strip()]
    for n in names:
        if n not in JOURNEYS:
            raise SystemExit(f"unknown journey {n!r}; known: {', '.join(JOURNEYS)}")

    from fastapi.testclient import TestClient

    from callbot.apps import api
    from callbot.config import Settings

    api.app.state.settings_override = Settings(
        agenda_generator_impl="template", large_provider="mock", writeback_provider="mock",
        incall_reasoning_enabled=True, rolling_extraction_enabled=True,
        working_set_loader="jnj", warm_reps=REP_ID,
    )

    all_calls: list[dict] = []
    prev: Optional[dict] = None
    summ: dict = {}
    rounds = args.max_rounds if args.until_converged else args.rounds
    with TestClient(api.app) as client:
        for rnd in range(1, rounds + 1):
            for name in names:
                for seed in range(args.seeds):
                    s0 = seed + (rnd - 1) * args.seeds  # fresh paraphrases each round
                    if not args.quiet:
                        print(f"\n[{name} seed={s0} noise={args.noise}]")
                    c = run_call(client, name, s0, args.noise, args.gap, not args.quiet,
                                 ahead_p=args.ahead)
                    bad = [k for k, v in c["checks"].items() if not v]
                    print(f"  -> {'PASS' if not bad else 'FAIL ' + ','.join(bad)}"
                          f"  end={c['stage']} (want {c['expect_stage']} reached)"
                          + (f"  BAD={c['mismatched']}" if c["mismatched"] else "")
                          + f"\n     path={'>'.join(c['path'])}"
                          + "".join(f"\n     ! {f}" for f in c.get("failures", [])))
                    all_calls.append(c)
            summ = summarize(all_calls)
            print_summary(summ, rnd)
            if args.coverage:
                print_coverage(summ)
            if args.until_converged and prev is not None:
                d_pass = abs(summ["pass_rate"] - prev["pass_rate"])
                d_p50 = abs(summ["wall_p50"] - prev["wall_p50"]) / max(prev["wall_p50"], 1.0)
                print(f"  drift: pass {d_pass:.1%}  p50 {d_p50:.1%}")
                if d_pass <= args.tol and d_p50 <= args.tol:
                    print(f"  CONVERGED after round {rnd}")
                    break
            prev = summ
    if args.out:
        Path(args.out).write_text(
            json.dumps({"summary": summ, "calls": all_calls}, indent=1, default=str),
            encoding="utf-8")
        print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
