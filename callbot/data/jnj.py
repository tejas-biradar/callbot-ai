"""Synthetic J&J field-force dataset (Darzalex + Tremfya) — pushable to a graph.

Models the real commercial structure from the role taxonomy:
  * Brands → Division → Disease group         (Darzalex=Oncology/Heme, Tremfya=Immunology)
  * Accounts (HCOs) → Region                   (cancer centers, AMCs, derm/GI clinics)
  * HCPs → affiliated with Accounts            (Heme-Onc, Dermatology, Gastroenterology)
  * Reps with ROLE + hierarchy:                OS/IS → DM → RBD → NSD  (reports_to)
        support roles (no promote):            MSL, FRM, OCE, KAM, ABS
  * Alignment edges:                           rep covers Account, promotes Brand, calls HCP

Deterministic (seeded) so fixtures are reproducible.

Build / inspect:
    python -m callbot.data.jnj            # build, push to graph, print stats + write fixtures
"""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass, field
from pathlib import Path

import networkx as nx

from callbot.interfaces import WorkingSetLoader
from callbot.models import HCP, Account, Product, Rep, WorkingSet
from callbot.registry import register

# ---------------------------------------------------------------------------
# Reference data
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Brand inventory + the per-product QUERY GRAPH.
#
# Each brand carries `followups` — the predefined questions the bot walks once that product
# is confirmed for the visit. They are PRODUCT-SPECIFIC by design: an intravesical bladder
# therapy (INLEXZO) asks about insertion procedures; a psoriasis biologic (Tremfya) never
# does — it asks about step-edits and injection training; a bispecific (Tecvayli/Talvey)
# asks about REMS + CRS monitoring; a CAR-T (Carvykti) about apheresis slotting; an in-office
# REMS therapy (Spravato) about administration/monitoring logistics. This is the graph of
# "what's worth asking" keyed to each product's clinical / administration / access reality.
# ---------------------------------------------------------------------------

BRANDS: list[dict] = [
    # ---- Oncology / Heme — multiple myeloma ----
    {"id": "brand_darzalex", "name": "Darzalex", "generic_name": "daratumumab",
     "division": "Oncology", "disease_group": "Heme", "aliases": ["dara", "darzalex faspro"],
     "followups": [
        "Which multiple myeloma patients did you discuss, and what line of therapy are they in?",
        "Are they using IV or the subcutaneous Faspro form — any chair-time or administration preference?",
        "What's the formulary / P&T status here, and is step-therapy required before Darzalex?",
        "Any combination regimen (with lenalidomide/bortezomib/dexamethasone) in play?",
     ]},
    {"id": "brand_tecvayli", "name": "Tecvayli", "generic_name": "teclistamab",
     "division": "Oncology", "disease_group": "Heme", "aliases": ["tec"],
     "followups": [
        "Any relapsed/refractory myeloma patients past prior lines who could be eligible for a bispecific?",
        "How is the step-up dosing and CRS/ICANS monitoring being set up — inpatient or outpatient initiation?",
        "What's the REMS enrollment status for the site?",
        "Any barriers around hospitalization or monitoring capacity?",
     ]},
    {"id": "brand_talvey", "name": "Talvey", "generic_name": "talquetamab",
     "division": "Oncology", "disease_group": "Heme", "aliases": ["tal"],
     "followups": [
        "Any R/R myeloma patients who'd be candidates for a GPRC5D bispecific?",
        "How is step-up dosing and CRS monitoring being handled?",
        "Any plan for managing the skin / nail / oral (dysgeusia) side-effect profile?",
        "Is the site REMS-enrolled?",
     ]},
    {"id": "brand_carvykti", "name": "Carvykti", "generic_name": "ciltacabtagene autoleucel",
     "division": "Oncology", "disease_group": "Heme", "aliases": ["car-t", "cilta-cel"],
     "followups": [
        "Any referrals or patients being evaluated for CAR-T, and where are they in workup?",
        "How's apheresis slot scheduling and the manufacturing turnaround looking?",
        "What's the bridging-therapy plan while awaiting product?",
        "Any logistics around the REMS-certified treatment center?",
     ]},
    # ---- Oncology / GU — bladder & prostate ----
    {"id": "brand_inlexzo", "name": "INLEXZO",
     "generic_name": "gemcitabine intravesical system (TAR-200)",
     "division": "Oncology", "disease_group": "GU/Bladder", "aliases": ["tar-200", "tar200"],
     "followups": [
        "Any upcoming cases that are eligible, or becoming eligible, for INLEXZO — and where are they in the treatment pathway (e.g. BCG-unresponsive NMIBC)?",
        "Are there any barriers or concerns preventing initiation of INLEXZO?",
        "Are any INLEXZO insertion procedures scheduled? (Please avoid patient names or identifiers.)",
        "For any scheduled insertions, do you have specific dates or case counts yet, or is it still being firmed up?",
        "Any support requests — like an OCE anatomical-model demo or procedure training — or other next steps?",
     ]},
    {"id": "brand_erleada", "name": "Erleada", "generic_name": "apalutamide",
     "division": "Oncology", "disease_group": "GU/Prostate", "aliases": ["apalutamide"],
     "followups": [
        "Any nmCRPC or mCSPC prostate patients you discussed for Erleada?",
        "Is concomitant ADT being continued?",
        "Any monitoring set up for falls/fractures or rash?",
        "What's the access route — formulary or specialty pharmacy?",
     ]},
    # ---- Oncology / Solid — lung ----
    {"id": "brand_rybrevant", "name": "Rybrevant", "generic_name": "amivantamab",
     "division": "Oncology", "disease_group": "Solid/Lung", "aliases": ["amivantamab"],
     "followups": [
        "Any NSCLC patients with EGFR exon-20 insertion (or tested/pending testing)?",
        "How is first-dose infusion-related-reaction management being handled?",
        "Is it being combined with lazertinib?",
        "Any interest in the subcutaneous formulation?",
     ]},
    # ---- Immunology — psoriasis / PsA / IBD (NO insertion; step-edits + injection training) ----
    {"id": "brand_tremfya", "name": "Tremfya", "generic_name": "guselkumab",
     "division": "Immunology", "disease_group": "Dermatology/Gastroenterology",
     "aliases": ["guselkumab"],
     "followups": [
        "Which indication was this about — plaque psoriasis, psoriatic arthritis, or IBD (UC/Crohn's)?",
        "Any prior biologics or a step-edit (e.g. TNF failure) required before Tremfya?",
        "What PASI / joint / endoscopic response are they seeing?",
        "Any self-injection (One-Press) training needs for the patient or staff?",
     ]},
    {"id": "brand_stelara", "name": "Stelara", "generic_name": "ustekinumab",
     "division": "Immunology", "disease_group": "Dermatology/Gastroenterology",
     "aliases": ["ustekinumab"],
     "followups": [
        "Which indication and line of therapy did you discuss?",
        "Any biosimilar or formulary pressure affecting access?",
        "How's maintenance dosing interval and adherence?",
     ]},
    # ---- Neuroscience — administration / REMS-heavy ----
    {"id": "brand_spravato", "name": "Spravato", "generic_name": "esketamine",
     "division": "Neuroscience", "disease_group": "Psychiatry", "aliases": ["esketamine"],
     "followups": [
        "Any treatment-resistant depression patients who'd be candidates?",
        "Is the site REMS-certified with the in-office two-hour monitoring set up?",
        "How is administration scheduling handled (twice-weekly induction)?",
        "What's the prior-auth / access status?",
     ]},
    {"id": "brand_invega", "name": "Invega Sustenna", "generic_name": "paliperidone palmitate",
     "division": "Neuroscience", "disease_group": "Psychiatry",
     "aliases": ["invega", "sustenna", "trinza", "hafyera", "paliperidone"],
     "followups": [
        "Any schizophrenia patients transitioning from oral to a long-acting injectable?",
        "How's injection scheduling and adherence support being handled?",
        "Which dosing interval — monthly, 3-month, or 6-month?",
     ]},
]

REGIONS: list[dict] = [
    {"id": "reg_east", "name": "East"},
    {"id": "reg_west", "name": "West"},
]

# disease group -> (HCP specialty, indication label)
HEME_SPECIALTY = "Hematologist-Oncologist"
DERM_SPECIALTY = "Dermatologist"
GI_SPECIALTY = "Gastroenterologist"

ONC_ACCOUNT_TYPES = [
    "NCI-Designated Cancer Center",
    "Academic Medical Center",
    "Community Oncology Practice",
    "Integrated Delivery Network",
]
IMMUNO_ACCOUNT_TYPES = [
    "Dermatology Clinic",
    "Gastroenterology Practice",
    "Academic Medical Center",
]

CITIES = {
    "reg_east": [("Boston", "MA"), ("New York", "NY"), ("Philadelphia", "PA"), ("Atlanta", "GA")],
    "reg_west": [("Los Angeles", "CA"), ("Seattle", "WA"), ("Denver", "CO"), ("Phoenix", "AZ")],
}

# ---- pharma-commercial account intelligence (typical of the domain) ----
BARRIERS_ONC = [
    "Formulary: Darzalex requires P&T committee review (next review Q3)",
    "Prior authorization required for all bispecifics (Tecvayli/Talvey)",
    "Step therapy: must document two prior lines before Darzalex Faspro",
    "Institutional NCCN pathway defaults to a competitor regimen in 1L",
    "Buy-and-bill margin concerns; site prefers specialty-pharmacy dispensing",
    "REMS / site-of-care: Carvykti (CAR-T) only at certified treatment center",
    "Restricted-access (no-see) policy; rep engagement via MSL only",
    "GPO contract favors competitor; off-contract products face price uplift",
    "340B acquisition dynamics influencing regimen selection",
    "Darzalex J9145 billing: claim units (per 10 mg) miscoded, holding reimbursement",
]
BARRIERS_IMM = [
    "Commercial payer step-edit: must fail a TNF inhibitor before Tremfya",
    "Prior authorization + heavy documentation burden for guselkumab",
    "Dermatology pathway currently favors a competitor IL-23 inhibitor",
    "Tremfya J1628 reimbursement: NDC-to-J-code crosswalk mismatch on claims",
]
INSIGHTS_ONC = [
    "High multiple-myeloma volume; established Darzalex Faspro adopter",
    "Tumor-board chair is a strong myeloma KOL and brand advocate",
    "Shifting to subcutaneous (Faspro) for chair-time efficiency",
    "Expanding CAR-T program; Carvykti referrals trending up",
    "P&T expected to add Tecvayli to formulary next quarter",
    "Competitor entrenched in 1L; opportunity in relapsed/refractory",
    "Strong nurse-navigator team — OCE engagement is high-yield",
]
INSIGHTS_IMM = [
    "Large psoriasis / PsA panel; IL-23 class growing at this account",
    "GI service line piloting Tremfya for Crohn's post-approval",
    "Early biologic adopter; receptive to head-to-head data discussions",
]

_FIRST = ["James", "Mary", "Robert", "Patricia", "John", "Jennifer", "Michael", "Linda",
          "David", "Elizabeth", "Priya", "Wei", "Carlos", "Aisha", "Sanjay", "Mei",
          "Omar", "Nina", "Diego", "Fatima", "Ravi", "Sofia", "Kenji", "Leila"]
_LAST = ["Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller", "Davis",
         "Rodriguez", "Martinez", "Patel", "Nguyen", "Kim", "Chen", "Okafor", "Russo",
         "Sharma", "Khan", "Singh", "Lopez", "Hernandez", "Wong", "Ali", "Reyes"]


@dataclass
class JnjDataset:
    brands: list[Product] = field(default_factory=list)
    accounts: list[Account] = field(default_factory=list)
    hcps: list[HCP] = field(default_factory=list)
    reps: list[Rep] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------


def build_jnj_dataset(seed: int = 42) -> JnjDataset:
    rng = random.Random(seed)
    ds = JnjDataset()

    def name() -> str:
        return f"Dr. {rng.choice(_FIRST)} {rng.choice(_LAST)}"

    def rep_name() -> str:
        return f"{rng.choice(_FIRST)} {rng.choice(_LAST)}"

    # ---- brands ----
    ds.brands = [Product(**b) for b in BRANDS]
    _attach_query_graphs(ds.brands)
    heme_brands = [b.id for b in ds.brands if b.disease_group == "Heme"]
    bispecific_brands = ["brand_tecvayli", "brand_talvey"]
    tremfya = ["brand_tremfya"]

    # ---- accounts + HCPs ----
    acct_n = 0
    hcp_n = 0
    accounts_by_region_div: dict[tuple[str, str], list[str]] = {}

    def add_account(region_id: str, division: str, types: list[str]) -> Account:
        nonlocal acct_n
        acct_n += 1
        city, state = rng.choice(CITIES[region_id])
        a = Account(
            id=f"acct_{acct_n:04d}",
            name=f"{city} {rng.choice(['Medical Center','Cancer Institute','Health System','Clinic','Specialty Group'])}",
            account_type=rng.choice(types),
            division_focus=[division],
            region_id=region_id,
            territory_id=f"terr_{region_id[-2:]}_{acct_n:02d}",
            city=city,
            state=state,
        )
        ds.accounts.append(a)
        accounts_by_region_div.setdefault((region_id, division), []).append(a.id)
        return a

    def add_hcps_for_account(a: Account) -> None:
        nonlocal hcp_n
        if "Oncology" in a.division_focus:
            specs = [(HEME_SPECIALTY, "Heme", "Oncology")]
            count = rng.randint(2, 4)
        else:
            specs = [(DERM_SPECIALTY, "Dermatology", "Immunology"),
                     (GI_SPECIALTY, "Gastroenterology", "Immunology")]
            count = rng.randint(2, 4)
        for _ in range(count):
            hcp_n += 1
            specialty, dg, div = rng.choice(specs)
            ds.hcps.append(HCP(
                id=f"hcp_{hcp_n:04d}",
                name=name(),
                specialty=specialty,
                tier=rng.choice(["A", "A", "B", "B", "C"]),
                segment=rng.choice(["High Potential", "Established", "Growth", "Maintain"]),
                territory_id=a.territory_id,
                account_ids=[a.id],
                division=div,
                disease_groups=[dg],
            ))

    for r in REGIONS:
        for _ in range(4):  # 4 oncology accounts / region
            add_hcps_for_account(add_account(r["id"], "Oncology", ONC_ACCOUNT_TYPES))
        for _ in range(3):  # 3 immunology accounts / region
            add_hcps_for_account(add_account(r["id"], "Immunology", IMMUNO_ACCOUNT_TYPES))

    # attach typical pharma-commercial barriers/insights to a few accounts
    onc_accts_all = [a for a in ds.accounts if "Oncology" in a.division_focus]
    imm_accts_all = [a for a in ds.accounts if "Immunology" in a.division_focus]
    for a in rng.sample(onc_accts_all, k=min(4, len(onc_accts_all))):
        a.barriers = rng.sample(BARRIERS_ONC, k=rng.randint(1, 3))
        a.insights = rng.sample(INSIGHTS_ONC, k=rng.randint(1, 2))
    for a in rng.sample(imm_accts_all, k=min(2, len(imm_accts_all))):
        a.barriers = rng.sample(BARRIERS_IMM, k=rng.randint(1, 2))
        a.insights = rng.sample(INSIGHTS_IMM, k=1)

    hcps_by_account: dict[str, list[str]] = {}
    for h in ds.hcps:
        for aid in h.account_ids:
            hcps_by_account.setdefault(aid, []).append(h.id)

    # ---- field-force hierarchy + alignment ----
    rep_n = {"OS": 0, "IS": 0, "DM": 0, "RBD": 0, "NSD": 0,
             "MSL": 0, "FRM": 0, "OCE": 0, "KAM": 0, "ABS": 0}

    def new_rep(role: str, **kw) -> Rep:
        rep_n[role] += 1
        rid = f"{role.lower()}_{rep_n[role]:03d}"
        r = Rep(id=rid, name=rep_name(), role=role, **kw)
        ds.reps.append(r)
        return r

    # National sales directors (one per division)
    nsd_onc = new_rep("NSD", division="Oncology", therapeutic_area="Oncology")
    nsd_imm = new_rep("NSD", division="Immunology", therapeutic_area="Immunology")

    # ---- Oncology / Heme: NSD -> RBD -> DM -> OS, aligned to oncology accounts ----
    sleeve_cycle = ["250-OH", "250-OI", "250-OK"]
    for r in REGIONS:
        rbd = new_rep("RBD", division="Oncology", disease_group="Heme",
                      manager_id=nsd_onc.id, region_id=r["id"], therapeutic_area="Heme")
        onc_accts = list(accounts_by_region_div.get((r["id"], "Oncology"), []))
        rng.shuffle(onc_accts)
        # 2 districts per region
        for d in range(2):
            dm = new_rep("DM", division="Oncology", disease_group="Heme",
                         manager_id=rbd.id, region_id=r["id"], district_id=f"dist_{r['id'][-2:]}_{d+1}",
                         therapeutic_area="Heme")
            # split this region's oncology accounts across the 2 DMs
            dm_accts = onc_accts[d::2]
            # 2 OS reps per DM, each gets a slice of the DM's accounts + their HCPs
            for o in range(2):
                os_accts = dm_accts[o::2]
                hcp_ids = [h for aid in os_accts for h in hcps_by_account.get(aid, [])]
                sleeve = sleeve_cycle[(d + o) % len(sleeve_cycle)]
                bag = ["brand_carvykti"] if sleeve == "250-OK" else heme_brands[:3]  # Dara,Tec,Tal
                new_rep("OS", division="Oncology", disease_group="Heme",
                        manager_id=dm.id, region_id=r["id"], district_id=dm.district_id,
                        sleeve=sleeve, therapeutic_area="Heme", can_promote=True,
                        territory_id=(os_accts[0] if os_accts else ""),
                        account_ids=os_accts, hcp_ids=hcp_ids, product_ids=bag)

    # ---- Immunology / Tremfya: NSD -> RBD -> DM -> IS ----
    for r in REGIONS[:1]:  # smaller immunology force
        rbd = new_rep("RBD", division="Immunology", disease_group="Dermatology/Gastroenterology",
                      manager_id=nsd_imm.id, region_id=r["id"], therapeutic_area="Immunology")
        imm_accts_all = []
        for rr in REGIONS:
            imm_accts_all += accounts_by_region_div.get((rr["id"], "Immunology"), [])
        rng.shuffle(imm_accts_all)
        for d in range(2):
            dm = new_rep("DM", division="Immunology", disease_group="Dermatology/Gastroenterology",
                         manager_id=rbd.id, region_id=r["id"], district_id=f"dist_imm_{d+1}",
                         therapeutic_area="Immunology")
            dm_accts = imm_accts_all[d::2]
            for s in range(2):
                is_accts = dm_accts[s::2]
                hcp_ids = [h for aid in is_accts for h in hcps_by_account.get(aid, [])]
                new_rep("IS", division="Immunology",
                        disease_group="Dermatology/Gastroenterology",
                        manager_id=dm.id, region_id=r["id"], district_id=dm.district_id,
                        therapeutic_area="Immunology", can_promote=True,
                        territory_id=(is_accts[0] if is_accts else ""),
                        account_ids=is_accts, hcp_ids=hcp_ids, product_ids=tremfya)

    # ---- support roles (non-promoting), aligned to disease group across a region ----
    def region_accounts(region_id: str, division: str) -> list[str]:
        return list(accounts_by_region_div.get((region_id, division), []))

    for r in REGIONS:
        onc = region_accounts(r["id"], "Oncology")
        # MSL (Heme) — scientific education, region-level
        new_rep("MSL", division="Oncology", disease_group="Heme", region_id=r["id"],
                can_promote=False, therapeutic_area="Heme",
                account_ids=onc, product_ids=heme_brands)
        # FRM — access & reimbursement
        new_rep("FRM", division="Oncology", disease_group="Heme", region_id=r["id"],
                can_promote=False, therapeutic_area="Heme",
                account_ids=onc, product_ids=heme_brands)
        # OCE — nurse/patient education
        new_rep("OCE", division="Oncology", disease_group="Heme", region_id=r["id"],
                can_promote=False, therapeutic_area="Heme",
                account_ids=onc, product_ids=heme_brands)
        # KAM — strategic, across Solid & Heme (here: all accounts in region)
        new_rep("KAM", division="Oncology", disease_group="Heme", region_id=r["id"],
                can_promote=False, therapeutic_area="Heme",
                account_ids=onc + region_accounts(r["id"], "Immunology"),
                product_ids=heme_brands)
        # ABS — bispecifics only (Tec, Tal)
        new_rep("ABS", division="Oncology", disease_group="Heme", region_id=r["id"],
                can_promote=False, therapeutic_area="Heme (bispecifics)",
                account_ids=onc, product_ids=bispecific_brands)
    # Immunology MSL + FRM (one each)
    imm_all = [a.id for a in ds.accounts if "Immunology" in a.division_focus]
    new_rep("MSL", division="Immunology", disease_group="Dermatology/Gastroenterology",
            can_promote=False, account_ids=imm_all, product_ids=tremfya)
    new_rep("FRM", division="Immunology", disease_group="Dermatology/Gastroenterology",
            can_promote=False, account_ids=imm_all, product_ids=tremfya)

    from callbot import demo
    if demo.active():
        _add_demo_pack(ds)  # DEMO_PACK: a fictional product, its doctors and accounts instead of INLEXZO's (callbot/demo/)
        return ds
    _add_gu_urology(ds)  # GU/Bladder: INLEXZO at a urology group, aligned to os_001
    _add_us_urology(ds)  # synthetic US urology accounts with documented INLEXZO barriers (OS reps)
    return ds


def _add_demo_pack(ds: JnjDataset) -> None:
    """The active demo pack's brand, accounts and doctors (its accounts file has the same shape as the US urology one), and
    its rep names. The real GU brand is taken out, so nothing a page lists can name it."""
    from callbot import demo
    b = demo.brand()
    ds.brands = [x for x in ds.brands if x.id != "brand_inlexzo"]
    ds.brands.append(Product(id=b["id"], name=b["name"], aliases=list(b.get("aliases") or []),
                             generic_name=b.get("generic_name", ""), division=b.get("division", ""),
                             disease_group=b.get("disease_group", "")))
    _add_us_urology(ds, demo.resolve(US_UROLOGY))
    reps = {r.id: r for r in ds.reps}
    for rid, over in ((demo.active() or {}).get("reps") or {}).items():
        if rid in reps:
            for k, v in over.items():
                setattr(reps[rid], k, v)


# Per-(brand, role) conversation TREES from the domain team (see callbot/legacy/query_graph.py).
# Every *.json in this folder declares its own `product_id` and `roles`, so adding a tree is
# dropping in a file. A brand with no tree for the calling rep's role keeps its flat
# `followups`.
QUERY_GRAPH_DIR = "fixtures/jnj/query_graphs"


def load_query_graphs(graph_dir: str = QUERY_GRAPH_DIR) -> dict[str, dict[str, dict]]:
    """Scan the folder -> {product_id: {role: graph}}. A file that is missing, malformed or
    does not name a product is skipped, never raised: a bad config file must degrade to the
    flat checklist, not break every call."""
    out: dict[str, dict[str, dict]] = {}
    base = Path(graph_dir)
    if not base.is_dir():
        return out
    for f in sorted(base.glob("*.json")):
        try:
            g = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        pid = g.get("product_id")
        if not pid or not g.get("nodes"):
            continue
        roles = g.get("roles") or ["*"]
        for role in roles:
            out.setdefault(pid, {})[str(role)] = g
    return out


def _attach_query_graphs(brands: list[Product],
                         graph_dir: str = QUERY_GRAPH_DIR) -> None:
    """Attach each brand's per-role trees onto Product.query_graphs."""
    registry = load_query_graphs(graph_dir)
    for b in brands:
        b.query_graphs = registry.get(b.id, {})


def _add_gu_urology(ds: JnjDataset) -> None:
    """Add a concrete GU/Bladder setup so the HCP->product->queries path is exercisable:
    a urology group practice + a urologist, aligned to os_001 with INLEXZO carried. The
    HCP's disease_group ('GU/Bladder') is what maps the visit to INLEXZO's follow-ups."""
    uro = Account(
        id="acct_uro", name="The Uro Group", account_type="Urology Group Practice",
        division_focus=["Oncology"], region_id="reg_east", territory_id="terr_uro",
        city="Cincinnati", state="OH",
        barriers=["INLEXZO prior authorization pending for the first commercial cases"],
        insights=["Strong INLEXZO interest; team requested a live anatomical-model demo"],
    )
    ds.accounts.append(uro)
    ds.hcps.append(HCP(
        id="hcp_uro_fulton", name="Dr. Matthew Fulton", specialty="Urologist",
        tier="A", segment="High Potential", territory_id="terr_uro",
        account_ids=["acct_uro"], division="Oncology", disease_groups=["GU/Bladder"],
    ))
    os1 = next((r for r in ds.reps if r.id == "os_001"), None)
    if os1 is not None:
        os1.account_ids = list(os1.account_ids) + ["acct_uro"]
        os1.hcp_ids = list(os1.hcp_ids) + ["hcp_uro_fulton"]
        os1.product_ids = list(os1.product_ids) + ["brand_inlexzo"]


US_UROLOGY = "fixtures/jnj/accounts/inlexzo_os_accounts.json"


def _add_us_urology(ds: JnjDataset, path: str = US_UROLOGY) -> None:
    """Synthetic US urology accounts and urologists for INLEXZO, aligned to OS reps (data in the fixture, not here). A
    missing file adds nothing."""
    p = Path(path)
    if not p.exists():
        return
    raw = json.loads(p.read_text(encoding="utf-8"))
    product = raw.get("product_id", "brand_inlexzo")
    specialty = raw.get("specialty", "Urologist")                  # a demo pack's file names its own
    division, group = raw.get("division", "Oncology"), raw.get("disease_group", "GU/Bladder")
    reps = {r.id: r for r in ds.reps}
    for a in raw.get("accounts") or []:
        ds.accounts.append(Account(id=a["id"], name=a["name"], account_type=a.get("account_type", ""),
                                   division_focus=[division], region_id=a.get("region_id", ""),
                                   territory_id=f"terr_{a['id']}", city=a.get("city", ""), state=a.get("state", "")))
    by_id = {a.id: a for a in ds.accounts}
    for h in raw.get("hcps") or []:
        ds.hcps.append(HCP(id=h["id"], name=h["name"], aliases=list(h.get("aliases") or []), specialty=specialty,
                           tier="A", segment="High Potential", territory_id=f"terr_{h['account']}",
                           account_ids=[h["account"]], division=division, disease_groups=[group]))
        for rid in h.get("reps") or []:
            r = reps.get(rid)
            if r is None:
                continue
            r.hcp_ids = list(r.hcp_ids) + [h["id"]]
            if h["account"] not in r.account_ids:
                r.account_ids = list(r.account_ids) + [h["account"]]
            if product not in r.product_ids:
                r.product_ids = list(r.product_ids) + [product]
    # the DOCUMENTED barriers are not attached here: they belong to one process-wide repository
    # (callbot/account_barriers.py), not to per-rep copies of the account


# ---------------------------------------------------------------------------
# Push to graph
# ---------------------------------------------------------------------------


def build_org_graph(ds: JnjDataset) -> nx.DiGraph:
    """Push the synthetic dataset into a networkx master graph."""
    g = nx.DiGraph()

    # divisions + disease groups
    for div in {b.division for b in ds.brands}:
        g.add_node(f"division:{div}", kind="division", name=div)
    for r in REGIONS:
        g.add_node(f"region:{r['id']}", kind="region", name=r["name"])

    # brands
    for b in ds.brands:
        g.add_node(f"brand:{b.id}", kind="brand", name=b.name, generic=b.generic_name)
        g.add_edge(f"brand:{b.id}", f"division:{b.division}", rel="in_division")
        g.add_node(f"disease_group:{b.disease_group}", kind="disease_group", name=b.disease_group)
        g.add_edge(f"brand:{b.id}", f"disease_group:{b.disease_group}", rel="treats")

    # accounts (+ barriers / insights as shared, queryable nodes)
    def _slug(prefix: str, text: str) -> str:
        return f"{prefix}:" + hashlib.blake2b(text.encode("utf-8"), digest_size=6).hexdigest()

    for a in ds.accounts:
        g.add_node(f"account:{a.id}", kind="account", name=a.name,
                   account_type=a.account_type)
        if a.region_id:
            g.add_edge(f"account:{a.id}", f"region:{a.region_id}", rel="in_region")
        for b in a.barriers:
            n = _slug("barrier", b)
            g.add_node(n, kind="barrier", text=b)
            g.add_edge(f"account:{a.id}", n, rel="has_barrier")
        for ins in a.insights:
            n = _slug("insight", ins)
            g.add_node(n, kind="insight", text=ins)
            g.add_edge(f"account:{a.id}", n, rel="has_insight")

    # hcps
    for h in ds.hcps:
        g.add_node(f"hcp:{h.id}", kind="hcp", name=h.name, specialty=h.specialty, tier=h.tier)
        for aid in h.account_ids:
            g.add_edge(f"hcp:{h.id}", f"account:{aid}", rel="affiliated_with")

    # reps + hierarchy + alignment
    for rep in ds.reps:
        g.add_node(f"rep:{rep.id}", kind="rep", name=rep.name, role=rep.role,
                   division=rep.division, disease_group=rep.disease_group, sleeve=rep.sleeve,
                   can_promote=rep.can_promote)
        if rep.manager_id:
            g.add_edge(f"rep:{rep.id}", f"rep:{rep.manager_id}", rel="reports_to")
        for aid in rep.account_ids:
            g.add_edge(f"rep:{rep.id}", f"account:{aid}", rel="covers")
        for hid in rep.hcp_ids:
            g.add_edge(f"rep:{rep.id}", f"hcp:{hid}", rel="calls_on")
        for pid in rep.product_ids:
            rel = "promotes" if rep.can_promote else "supports"
            g.add_edge(f"rep:{rep.id}", f"brand:{pid}", rel=rel)

    return g


# ---------------------------------------------------------------------------
# Fixtures + working-set bridge to the call-logging store
# ---------------------------------------------------------------------------


def working_set_for(ds: JnjDataset, rep_id: str) -> WorkingSet:
    """Derive a call-logging WorkingSet for a field rep (OS/IS) from the master data.

    This is how a rep's per-call working subgraph is hydrated from the org graph
    (§19.4): only that rep's aligned HCPs, brands, and accounts.
    """
    rep = next(r for r in ds.reps if r.id == rep_id)
    hcp_ids = set(rep.hcp_ids)
    prod_ids = set(rep.product_ids)
    acct_ids = set(rep.account_ids)
    return WorkingSet(
        rep=rep,
        hcps=[h for h in ds.hcps if h.id in hcp_ids],
        products=[b for b in ds.brands if b.id in prod_ids],
        accounts=[a for a in ds.accounts if a.id in acct_ids],
    )


@register("jnj", WorkingSetLoader)
class JnjWorkingSetLoader(WorkingSetLoader):
    """Hydrates per-rep working sets (with account barriers/insights) from the
    synthetic J&J master data — so the whole system (surfacer included) is coherent."""

    _DS: JnjDataset | None = None

    def _data(self) -> JnjDataset:
        if JnjWorkingSetLoader._DS is None:
            JnjWorkingSetLoader._DS = build_jnj_dataset()
        return JnjWorkingSetLoader._DS

    def load_working_set(self, rep_id: str) -> WorkingSet:
        ds = self._data()
        if rep_id not in {r.id for r in ds.reps}:
            # Never substitute another rep: a mistyped id would start — and log — a call as a
            # different, real rep. Startup warming skips unknown ids instead (GraphWarmer).
            from callbot.interfaces import UnknownRepError
            raise UnknownRepError(rep_id)
        return working_set_for(ds, rep_id)

    @staticmethod
    def first_barrier_os(ds: JnjDataset) -> tuple[str, str]:
        """Return (os_rep_id, hcp_id) for an OS rep at an account with barriers."""
        baccts = {a.id for a in ds.accounts if a.barriers}
        for r in ds.reps:
            if r.role == "OS":
                for aid in r.account_ids:
                    if aid in baccts:
                        h = next((x for x in ds.hcps
                                  if aid in x.account_ids and x.id in r.hcp_ids), None)
                        if h:
                            return r.id, h.id
        raise LookupError("no barrier-rich OS rep")


def write_fixtures(ds: JnjDataset, out_dir: str = "fixtures/jnj") -> None:
    p = Path(out_dir)
    p.mkdir(parents=True, exist_ok=True)
    (p / "brands.json").write_text(
        json.dumps([b.model_dump() for b in ds.brands], indent=2), encoding="utf-8")
    (p / "accounts.json").write_text(
        json.dumps([a.model_dump() for a in ds.accounts], indent=2), encoding="utf-8")
    (p / "hcps.json").write_text(
        json.dumps([h.model_dump() for h in ds.hcps], indent=2), encoding="utf-8")
    (p / "reps.json").write_text(
        json.dumps([r.model_dump() for r in ds.reps], indent=2), encoding="utf-8")


def main() -> None:
    ds = build_jnj_dataset()
    g = build_org_graph(ds)
    write_fixtures(ds)

    from collections import Counter

    kinds = Counter(d["kind"] for _, d in g.nodes(data=True))
    rels = Counter(d["rel"] for _, _, d in g.edges(data=True))
    role_counts = Counter(r.role for r in ds.reps)

    print("=" * 66)
    print("  Synthetic J&J dataset pushed to graph (Darzalex + Tremfya)")
    print("=" * 66)
    print(f"  brands={len(ds.brands)}  accounts={len(ds.accounts)}  "
          f"hcps={len(ds.hcps)}  reps={len(ds.reps)}")
    print(f"  graph: {g.number_of_nodes()} nodes / {g.number_of_edges()} edges")
    print(f"  node kinds : {dict(kinds)}")
    print(f"  edge rels  : {dict(rels)}")
    print(f"  rep roles  : {dict(role_counts)}")
    print("-" * 66)

    # sample traversal 1 — an OS rep's reporting chain up to NSD
    os_rep = next(r for r in ds.reps if r.role == "OS")
    chain, cur = [], f"rep:{os_rep.id}"
    while cur:
        chain.append(g.nodes[cur]["role"] + ":" + g.nodes[cur]["name"])
        ups = [v for _, v, d in g.out_edges(cur, data=True) if d["rel"] == "reports_to"]
        cur = ups[0] if ups else None
    print(f"  Hierarchy for OS {os_rep.name} ({os_rep.sleeve}):")
    print("    " + "  →  ".join(chain))

    # sample traversal 2 — what that OS rep covers (Darzalex alignment)
    accts = [v for _, v, d in g.out_edges(f"rep:{os_rep.id}", data=True) if d["rel"] == "covers"]
    brands = [g.nodes[v]["name"] for _, v, d in g.out_edges(f"rep:{os_rep.id}", data=True)
              if d["rel"] == "promotes"]
    print(f"  OS {os_rep.name} promotes {brands}, covers {len(accts)} accounts, "
          f"{len(os_rep.hcp_ids)} HCPs")

    # sample traversal 3 — everyone touching one account + its intelligence
    if accts:
        a0 = accts[0]
        touchers = [(g.nodes[u]["role"], g.nodes[u]["name"])
                    for u, _, d in g.in_edges(a0, data=True) if d["rel"] == "covers"]
        print(f"  Account {g.nodes[a0]['name']} is covered by:")
        for role, nm in touchers:
            print(f"    - {role}: {nm}")

    # sample traversal 4 — account intelligence (barriers / insights)
    rich = next((a for a in ds.accounts if a.barriers and a.insights), None)
    if rich:
        print("-" * 66)
        print(f"  Account intelligence — {rich.name} ({rich.account_type}):")
        for b in rich.barriers:
            print(f"    ⛔ barrier : {b}")
        for ins in rich.insights:
            print(f"    💡 insight : {ins}")

    # sample traversal 5 — find all accounts sharing a given barrier (graph query)
    barrier_nodes = [(n, d["text"]) for n, d in g.nodes(data=True) if d["kind"] == "barrier"]
    if barrier_nodes:
        bn, btext = barrier_nodes[0]
        affected = [g.nodes[u]["name"] for u, _, d in g.in_edges(bn, data=True)
                    if d["rel"] == "has_barrier"]
        print("-" * 66)
        print(f"  Accounts sharing barrier \"{btext}\":")
        for nm in affected:
            print(f"    - {nm}")

    print("=" * 66)
    print("  fixtures written to fixtures/jnj/{brands,accounts,hcps,reps}.json")


if __name__ == "__main__":
    main()
