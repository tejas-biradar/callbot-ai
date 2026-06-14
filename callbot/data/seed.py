"""Seed working set and fixture writer for offline dev/test (§12 Phase 0).

Run directly to regenerate fixture files::

    python -m callbot.data.seed
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from callbot.models import (
    AgendaItem,
    Commitment,
    HCP,
    Interaction,
    Objection,
    Product,
    Rep,
    Sample,
    Sentiment,
    WorkingSet,
)


# ---------------------------------------------------------------------------
# Products
# ---------------------------------------------------------------------------

def _products() -> list[Product]:
    return [
        Product(
            id="prod_cardiox",
            name="Cardiox",
            aliases=["cardio x", "cardiax", "cardio-x"],
        ),
        Product(
            id="prod_neuroline",
            name="Neuroline",
            aliases=["neuro line", "neuro-line"],
        ),
        Product(
            id="prod_pulmoease",
            name="Pulmoease",
            aliases=["pulmo ease", "pulmo-ease", "pulmease"],
        ),
    ]


# ---------------------------------------------------------------------------
# HCPs
# ---------------------------------------------------------------------------

def _hcps() -> list[HCP]:
    return [
        # Cold-start HCP — no prior history (the two-visit acceptance scenario)
        HCP(
            id="hcp_sharma",
            name="Dr. Sharma",
            aliases=["sharma", "dr sharma"],
            specialty="Cardiology",
            tier="A",
            segment="High Potential",
            territory_id="T1",
        ),
        # HCPs with existing history
        HCP(
            id="hcp_chen",
            name="Dr. Chen",
            aliases=["chen", "dr chen"],
            specialty="Neurology",
            tier="B",
            segment="Established",
            territory_id="T1",
        ),
        HCP(
            id="hcp_patel",
            name="Dr. Patel",
            aliases=["patel", "dr patel"],
            specialty="Cardiology",
            tier="A",
            segment="High Potential",
            territory_id="T1",
        ),
        HCP(
            id="hcp_nguyen",
            name="Dr. Nguyen",
            aliases=["nguyen", "dr nguyen"],
            specialty="Pulmonology",
            tier="B",
            segment="Growth",
            territory_id="T1",
        ),
        HCP(
            id="hcp_okafor",
            name="Dr. Okafor",
            aliases=["okafor", "dr okafor"],
            specialty="General Practice",
            tier="C",
            segment="Maintenance",
            territory_id="T1",
        ),
        HCP(
            id="hcp_russo",
            name="Dr. Russo",
            aliases=["russo", "dr russo"],
            specialty="Cardiology",
            tier="A",
            segment="High Potential",
            territory_id="T1",
        ),
    ]


# ---------------------------------------------------------------------------
# Rep
# ---------------------------------------------------------------------------

def _rep(hcps: list[HCP], products: list[Product]) -> Rep:
    return Rep(
        id="rep1",
        name="Alex Morgan",
        territory_id="T1",
        hcp_ids=[h.id for h in hcps],
        product_ids=[p.id for p in products],
    )


# ---------------------------------------------------------------------------
# Historical interactions, commitments, and objections
# (Only for non-Sharma HCPs so cold-start is pristine)
# ---------------------------------------------------------------------------

def _interactions() -> list[Interaction]:
    return [
        # Dr. Chen — two prior visits, Neuroline focus
        Interaction(
            id="int_chen_001",
            hcp_id="hcp_chen",
            rep_id="rep1",
            date="2026-04-10",
            products_discussed=["prod_neuroline"],
            samples=[Sample(product_id="prod_neuroline", qty=6)],
            key_points=(
                "Dr. Chen expressed interest in Neuroline for treatment-resistant cases. "
                "Reviewed the Phase III data together. She asked about long-term safety data."
            ),
            objections=["Concerned about insurance coverage and prior-auth burden"],
            commitments=["Send the insurance coverage summary"],
            sentiment=Sentiment.positive,
            adverse_event_flag=False,
            raw_transcript="",
        ),
        Interaction(
            id="int_chen_002",
            hcp_id="hcp_chen",
            rep_id="rep1",
            date="2026-05-15",
            products_discussed=["prod_neuroline", "prod_cardiox"],
            samples=[Sample(product_id="prod_neuroline", qty=4)],
            key_points=(
                "Followed up on insurance coverage. Dr. Chen confirmed prior-auth was approved "
                "for two patients. Briefly introduced Cardiox for co-morbid cardiology cases."
            ),
            objections=[],
            commitments=["Share Cardiox dosing guide"],
            sentiment=Sentiment.positive,
            adverse_event_flag=False,
            raw_transcript="",
        ),
        # Dr. Patel — one prior visit, Cardiox focus
        Interaction(
            id="int_patel_001",
            hcp_id="hcp_patel",
            rep_id="rep1",
            date="2026-05-01",
            products_discussed=["prod_cardiox"],
            samples=[Sample(product_id="prod_cardiox", qty=10)],
            key_points=(
                "Dr. Patel is receptive to Cardiox for high-risk HF patients. "
                "Discussed the RALES sub-analysis. She raised a concern about the "
                "pricing vs generic alternatives."
            ),
            objections=["Price compared to generic alternatives"],
            commitments=["Send the head-to-head comparison study"],
            sentiment=Sentiment.neutral,
            adverse_event_flag=False,
            raw_transcript="",
        ),
        # Dr. Nguyen — one visit, Pulmoease
        Interaction(
            id="int_nguyen_001",
            hcp_id="hcp_nguyen",
            rep_id="rep1",
            date="2026-05-20",
            products_discussed=["prod_pulmoease"],
            samples=[Sample(product_id="prod_pulmoease", qty=8)],
            key_points=(
                "Dr. Nguyen is interested in Pulmoease for moderate COPD patients. "
                "Reviewed inhaler technique and step-therapy requirements."
            ),
            objections=["Step-therapy requirements delay first prescription"],
            commitments=["Provide step-therapy exception letter template"],
            sentiment=Sentiment.neutral,
            adverse_event_flag=False,
            raw_transcript="",
        ),
        # Dr. Okafor — one visit, general
        Interaction(
            id="int_okafor_001",
            hcp_id="hcp_okafor",
            rep_id="rep1",
            date="2026-05-25",
            products_discussed=["prod_cardiox", "prod_pulmoease"],
            samples=[
                Sample(product_id="prod_cardiox", qty=4),
                Sample(product_id="prod_pulmoease", qty=4),
            ],
            key_points=(
                "Brief drop-in visit. Dr. Okafor is cautious about adding new medications "
                "for elderly patients. Left samples for both products."
            ),
            objections=["Polypharmacy concern in elderly patients"],
            commitments=[],
            sentiment=Sentiment.neutral,
            adverse_event_flag=False,
            raw_transcript="",
        ),
        # Dr. Russo — one visit, Cardiox enthusiast
        Interaction(
            id="int_russo_001",
            hcp_id="hcp_russo",
            rep_id="rep1",
            date="2026-05-28",
            products_discussed=["prod_cardiox"],
            samples=[Sample(product_id="prod_cardiox", qty=12)],
            key_points=(
                "Dr. Russo is an early adopter and has already started three patients on Cardiox. "
                "Asked about the speaker program and CME opportunities."
            ),
            objections=[],
            commitments=["Invite to the June Cardiox speaker dinner"],
            sentiment=Sentiment.positive,
            adverse_event_flag=False,
            raw_transcript="",
        ),
    ]


def _commitments() -> list[Commitment]:
    return [
        Commitment(
            id="cmt_chen_001",
            hcp_id="hcp_chen",
            text="Send the insurance coverage summary for Neuroline",
            created_call_id="int_chen_001",
            status="closed",
            due="2026-04-17",
        ),
        Commitment(
            id="cmt_chen_002",
            hcp_id="hcp_chen",
            text="Share Cardiox dosing guide",
            created_call_id="int_chen_002",
            status="open",
            due="2026-05-22",
        ),
        Commitment(
            id="cmt_patel_001",
            hcp_id="hcp_patel",
            text="Send the head-to-head comparison study for Cardiox vs generics",
            created_call_id="int_patel_001",
            status="open",
            due="2026-05-08",
        ),
        Commitment(
            id="cmt_nguyen_001",
            hcp_id="hcp_nguyen",
            text="Provide step-therapy exception letter template for Pulmoease",
            created_call_id="int_nguyen_001",
            status="open",
            due="2026-05-27",
        ),
        Commitment(
            id="cmt_russo_001",
            hcp_id="hcp_russo",
            text="Invite Dr. Russo to the June Cardiox speaker dinner",
            created_call_id="int_russo_001",
            status="open",
            due="2026-06-10",
        ),
    ]


def _objections() -> list[Objection]:
    return [
        Objection(
            id="obj_chen_001",
            hcp_id="hcp_chen",
            text="Concerned about insurance coverage and prior-auth burden for Neuroline",
            created_call_id="int_chen_001",
            status="addressed",
        ),
        Objection(
            id="obj_patel_001",
            hcp_id="hcp_patel",
            text="Price of Cardiox compared to generic alternatives",
            created_call_id="int_patel_001",
            status="open",
        ),
        Objection(
            id="obj_nguyen_001",
            hcp_id="hcp_nguyen",
            text="Step-therapy requirements delay first Pulmoease prescription",
            created_call_id="int_nguyen_001",
            status="open",
        ),
        Objection(
            id="obj_okafor_001",
            hcp_id="hcp_okafor",
            text="Polypharmacy concern for elderly patients on multiple agents",
            created_call_id="int_okafor_001",
            status="open",
        ),
    ]


def _cached_agendas(hcps: list[HCP]) -> dict[str, list[AgendaItem]]:
    """Pre-built agenda cache for HCPs with history.

    Dr. Sharma has NO cached agenda (cold-start scenario).
    """
    agendas: dict[str, list[AgendaItem]] = {}

    # Dr. Chen — history-derived agenda
    agendas["hcp_chen"] = [
        AgendaItem(
            id="ag_chen_001",
            hcp_id="hcp_chen",
            target_slot="commitments_next_steps",
            phrased_question=(
                "Did you have a chance to review the Cardiox dosing guide I sent over?"
            ),
            rationale="Open commitment from 2026-05-15 visit — Cardiox dosing guide not yet confirmed.",
            priority=1.0,
            source_facts=["Open commitment: Share Cardiox dosing guide (int_chen_002)"],
        ),
        AgendaItem(
            id="ag_chen_002",
            hcp_id="hcp_chen",
            target_slot="products_discussed",
            phrased_question=(
                "Were you able to start any patients on Neuroline since we last spoke?"
            ),
            rationale="Neuroline was key focus of both prior visits; tracking prescription uptake.",
            priority=0.9,
            source_facts=[
                "Neuroline discussed in int_chen_001 and int_chen_002",
                "Prior-auth approved for two patients (int_chen_002)",
            ],
        ),
        AgendaItem(
            id="ag_chen_003",
            hcp_id="hcp_chen",
            target_slot="samples",
            phrased_question="How are you finding the Neuroline samples — do you need a top-up?",
            rationale="Samples left in both prior visits; check utilization.",
            priority=0.7,
            source_facts=["6 Neuroline samples left (int_chen_001)", "4 Neuroline samples left (int_chen_002)"],
        ),
    ]

    # Dr. Patel — open objection + commitment
    agendas["hcp_patel"] = [
        AgendaItem(
            id="ag_patel_001",
            hcp_id="hcp_patel",
            target_slot="commitments_next_steps",
            phrased_question=(
                "Were you able to look at the head-to-head comparison study for Cardiox I sent over?"
            ),
            rationale="Open commitment from 2026-05-01 — comparison study still outstanding.",
            priority=1.0,
            source_facts=["Open commitment: Send head-to-head comparison study (int_patel_001)"],
        ),
        AgendaItem(
            id="ag_patel_002",
            hcp_id="hcp_patel",
            target_slot="objections",
            phrased_question=(
                "Has the pricing concern for Cardiox been addressed since we last met?"
            ),
            rationale="Open objection about pricing vs generics needs follow-up.",
            priority=0.95,
            source_facts=["Open objection: Price vs generics (obj_patel_001)"],
        ),
    ]

    # Minimal agendas for the rest
    agendas["hcp_nguyen"] = [
        AgendaItem(
            id="ag_nguyen_001",
            hcp_id="hcp_nguyen",
            target_slot="commitments_next_steps",
            phrased_question=(
                "Did the step-therapy exception letter help get Pulmoease approved for your patients?"
            ),
            rationale="Open commitment: step-therapy exception letter.",
            priority=1.0,
            source_facts=["Open commitment: step-therapy exception letter (int_nguyen_001)"],
        ),
    ]

    agendas["hcp_russo"] = [
        AgendaItem(
            id="ag_russo_001",
            hcp_id="hcp_russo",
            target_slot="commitments_next_steps",
            phrased_question=(
                "Have you received the invite for the June Cardiox speaker dinner?"
            ),
            rationale="Open commitment: June speaker dinner invite.",
            priority=1.0,
            source_facts=["Open commitment: June Cardiox speaker dinner (int_russo_001)"],
        ),
    ]

    # hcp_sharma — deliberately omitted (cold-start)
    # hcp_okafor — no cached agenda (new relationship)

    return agendas


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_seed_working_set() -> WorkingSet:
    """Build and return the seed WorkingSet in memory.

    Dr. Sharma has NO prior interactions, commitments, or objections (cold-start).
    All other HCPs have at least one interaction so history-derived agendas work.
    """
    products = _products()
    hcps = _hcps()
    rep = _rep(hcps, products)
    interactions = _interactions()
    commitments = _commitments()
    objections = _objections()
    cached_agendas = _cached_agendas(hcps)

    return WorkingSet(
        rep=rep,
        hcps=hcps,
        products=products,
        interactions=interactions,
        commitments=commitments,
        objections=objections,
        cached_agendas=cached_agendas,
    )


def write_fixtures(fixtures_dir: str = "fixtures") -> None:
    """Write fixture JSON files to *fixtures_dir*.  Idempotent (overwrites)."""
    out = Path(fixtures_dir)
    out.mkdir(parents=True, exist_ok=True)

    ws = build_seed_working_set()

    # products.json
    products_path = out / "products.json"
    products_path.write_text(
        json.dumps([p.model_dump() for p in ws.products], indent=2),
        encoding="utf-8",
    )

    # hcps.json
    hcps_path = out / "hcps.json"
    hcps_path.write_text(
        json.dumps([h.model_dump() for h in ws.hcps], indent=2),
        encoding="utf-8",
    )

    # history.json — reps + interactions + commitments + objections + cached_agendas
    history: dict = {
        "reps": [ws.rep.model_dump()],
        "interactions": [i.model_dump() for i in ws.interactions],
        "commitments": [c.model_dump() for c in ws.commitments],
        "objections": [o.model_dump() for o in ws.objections],
        "cached_agendas": {
            hcp_id: [item.model_dump() for item in items]
            for hcp_id, items in ws.cached_agendas.items()
        },
    }
    history_path = out / "history.json"
    history_path.write_text(json.dumps(history, indent=2), encoding="utf-8")

    print(f"Fixtures written to {out.resolve()}")
    print(f"  products.json  — {len(ws.products)} products")
    print(f"  hcps.json      — {len(ws.hcps)} HCPs")
    print(
        f"  history.json   — {len(ws.interactions)} interactions, "
        f"{len(ws.commitments)} commitments, "
        f"{len(ws.objections)} objections, "
        f"{len(ws.cached_agendas)} cached agendas"
    )


if __name__ == "__main__":
    write_fixtures()
