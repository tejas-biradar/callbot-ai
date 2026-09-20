"""NetworkxGraphStore — in-memory working-set graph + snapshot persistence (§8.1, §19).

Holds the rep's working set in a networkx.DiGraph for relational traversal
plus plain dicts for O(1) id-lookup.  No LLM, no network.
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Optional

import networkx as nx
from rapidfuzz import fuzz

import hashlib

from callbot.interfaces import GraphStore, StorePersistence
from callbot.models import (
    Account,
    AgendaItem,
    Commitment,
    HCP,
    HCPContext,
    Interaction,
    Objection,
    Product,
    Rep,
    WorkingSet,
)
from callbot.registry import register


def _slug(prefix: str, text: str) -> str:
    return f"{prefix}:" + hashlib.blake2b(text.encode("utf-8"), digest_size=6).hexdigest()


# Barriers extracted from speech are paraphrased slightly differently each time the rolling
# extractor re-runs ("meds may not reach hospital" vs "medications might not arrive…"), so
# exact-text dedup isn't enough. token_set_ratio >= this => treat as the SAME issue. The
# threshold sits well above cross-issue similarity (~45) and at/below paraphrase similarity.
_BARRIER_DEDUP_RATIO = 80


def _norm_barrier(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", " ", (text or "").lower()).strip()


# ---- barrier categorization (used for category-aware follow-ups) -------------
# Order matters: billing/J-code patterns win over the generic access bucket.
_CATEGORY_RES: list[tuple[str, "re.Pattern[str]"]] = [
    ("billing", re.compile(r"\b(j-?codes?|j\d{4}|ndc|billing|reimburs\w*|claims?|"
                           r"denials?|unit[s]?\b|acquisition cost|340b)\b", re.IGNORECASE)),
    ("prior_auth", re.compile(r"\b(prior[\s-]?auth\w*|step[\s-]?therapy|pre[\s-]?cert\w*|"
                              r"\bpa\b)\b", re.IGNORECASE)),
    ("formulary", re.compile(r"\b(formular\w+|p\s*&\s*t|p\.?t\.? (review|committee)|"
                             r"committee|tier)\b", re.IGNORECASE)),
    ("copay", re.compile(r"\b(co-?pay\w*|out-of-pocket|patient assistance|copay card|"
                         r"financial)\b", re.IGNORECASE)),
    ("clinical", re.compile(r"\b(efficacy|safety|side[\s-]?effect|tolerab\w+|dosing|"
                            r"pathway|guideline)\b", re.IGNORECASE)),
]
_JCODE_RE = re.compile(r"\bJ\d{4}\b")


def categorize_barrier(text: str) -> str:
    for cat, rx in _CATEGORY_RES:
        if rx.search(text):
            return cat
    return "access"


def _extract_code(text: str) -> Optional[str]:
    m = _JCODE_RE.search(text)
    return m.group(0) if m else None


# Commitments/objections this similar to one already open are the same fact re-worded.
_NEAR_DUP_THRESHOLD = 85


def _near_duplicate(text: str, existing) -> bool:
    """True when `text` is a re-phrasing of any `existing` text (token-set similarity).

    Token-set scoring ignores word order and filler, so "follow up on the post-BCG patient"
    and "follow up on that post-BCG patient case" match, while genuinely different promises
    ("send the dossier" vs "book the OCE demo") do not."""
    t = (text or "").strip().lower()
    if not t:
        return False
    try:
        from rapidfuzz import fuzz
    except Exception:                      # no rapidfuzz: fall back to exact match only
        return any(t == (e or "").strip().lower() for e in existing)
    return any(fuzz.token_set_ratio(t, (e or "").strip().lower()) >= _NEAR_DUP_THRESHOLD
               for e in existing)


_PAIR_SEP = "\u241f"          # a separator that cannot occur in an id


def _pair_key(pair: tuple[str, str]) -> str:
    """(hcp_id, product) -> one JSON-safe key."""
    return f"{pair[0]}{_PAIR_SEP}{pair[1]}"


def _split_pair(key: str) -> tuple[str, str]:
    hcp, _, product = key.partition(_PAIR_SEP)
    return hcp, product


@register("networkx", GraphStore)
class NetworkxGraphStore(GraphStore, StorePersistence):
    """In-memory GraphRAG store backed by networkx + O(1) dicts (§19.1)."""

    def __init__(self) -> None:
        # Re-entrant lock: background lanes (enrichment) write while the fast path
        # reads context; networkx is not thread-safe. RLock so a write that reads
        # (e.g. account_for_hcp) doesn't deadlock.
        self._lock = threading.RLock()
        self._graph: nx.DiGraph = nx.DiGraph()

        # O(1) lookup dicts
        self._hcps: dict[str, HCP] = {}
        self._products: dict[str, Product] = {}
        self._interactions: dict[str, Interaction] = {}
        self._commitments: dict[str, Commitment] = {}
        self._objections: dict[str, Objection] = {}
        self._accounts: dict[str, Account] = {}
        self._cached_agendas: dict[str, list[AgendaItem]] = {}
        # (hcp_id, product) -> query-graph stage; survives between calls in this hot store.
        self._product_stage: dict[tuple[str, str], str] = {}
        # (hcp_id, product) -> the STATE OF PLAY after the last call: an opaque JSON document owned by the dialogue core
        # (debrief/record.py:OnFile). The store persists it; it never interprets it.
        self._visit_state: dict[tuple[str, str], dict] = {}

        # rep_id -> list[hcp_id]  (loaded from Rep.hcp_ids on hydrate)
        self._rep_hcp_ids: dict[str, list[str]] = {}
        # rep_id -> list[product_id]
        self._rep_product_ids: dict[str, list[str]] = {}

        self._rep: Optional[Rep] = None

    # ------------------------------------------------------------------
    # GraphStore — hydration
    # ------------------------------------------------------------------

    def hydrate(self, working_set: WorkingSet) -> None:  # noqa: D102
        """Load all nodes/edges from a WorkingSet into the graph and dicts."""
        self._rep = working_set.rep
        rep = working_set.rep

        # Rep node
        self._graph.add_node(f"rep:{rep.id}", kind="rep", rep_id=rep.id)
        self._rep_hcp_ids[rep.id] = list(rep.hcp_ids)
        self._rep_product_ids[rep.id] = list(rep.product_ids)

        # Products
        for p in working_set.products:
            self._products[p.id] = p
            self._graph.add_node(f"product:{p.id}", kind="product", product_id=p.id)
            if p.id in rep.product_ids:
                self._graph.add_edge(f"rep:{rep.id}", f"product:{p.id}", rel="carries")

        # Accounts (+ barriers/insights as associated nodes, pullable via traversal)
        for a in working_set.accounts:
            self._accounts[a.id] = a
            self._graph.add_node(f"account:{a.id}", kind="account", account_id=a.id)
            for b in a.barriers:
                bn = _slug("barrier", b)
                self._graph.add_node(bn, kind="barrier", text=b)
                self._graph.add_edge(f"account:{a.id}", bn, rel="has_barrier")
            for ins in a.insights:
                inn = _slug("insight", ins)
                self._graph.add_node(inn, kind="insight", text=ins)
                self._graph.add_edge(f"account:{a.id}", inn, rel="has_insight")

        # HCPs (+ affiliation edges to their accounts)
        for hcp in working_set.hcps:
            self._hcps[hcp.id] = hcp
            self._graph.add_node(f"hcp:{hcp.id}", kind="hcp", hcp_id=hcp.id)
            self._graph.add_edge(f"rep:{rep.id}", f"hcp:{hcp.id}", rel="covers")
            for aid in hcp.account_ids:
                if f"account:{aid}" in self._graph:
                    self._graph.add_edge(f"hcp:{hcp.id}", f"account:{aid}", rel="affiliated_with")

        # Interactions
        for interaction in working_set.interactions:
            self._interactions[interaction.id] = interaction
            self._graph.add_node(
                f"interaction:{interaction.id}",
                kind="interaction",
                interaction_id=interaction.id,
            )
            self._graph.add_edge(
                f"interaction:{interaction.id}",
                f"hcp:{interaction.hcp_id}",
                rel="with",
            )
            for pid in interaction.products_discussed:
                if f"product:{pid}" in self._graph:
                    self._graph.add_edge(
                        f"interaction:{interaction.id}",
                        f"product:{pid}",
                        rel="discussed",
                    )

        # Commitments
        for c in working_set.commitments:
            self._commitments[c.id] = c
            self._graph.add_node(
                f"commitment:{c.id}", kind="commitment", commitment_id=c.id
            )
            self._graph.add_edge(
                f"commitment:{c.id}", f"hcp:{c.hcp_id}", rel="for_hcp"
            )

        # Objections
        for o in working_set.objections:
            self._objections[o.id] = o
            self._graph.add_node(
                f"objection:{o.id}", kind="objection", objection_id=o.id
            )
            self._graph.add_edge(
                f"objection:{o.id}", f"hcp:{o.hcp_id}", rel="raised_by"
            )

        # Cached agendas
        for hcp_id, items in working_set.cached_agendas.items():
            self._cached_agendas[hcp_id] = list(items)

    # ------------------------------------------------------------------
    # GraphStore — context query
    # ------------------------------------------------------------------

    def get_hcp_context(self, hcp_id: str) -> HCPContext:  # noqa: D102
        # Hold the lock across the whole traversal so a concurrent enrichment write
        # (background lane) can't mutate the graph mid-iteration.
        with self._lock:
            return self._hcp_context_locked(hcp_id)

    def _hcp_context_locked(self, hcp_id: str) -> HCPContext:
        hcp = self._hcps.get(hcp_id)
        if hcp is None:
            raise KeyError(f"HCP '{hcp_id}' not found in store")

        # Interactions for this HCP — via graph traversal
        interactions: list[Interaction] = []
        for node, data in self._graph.nodes(data=True):
            if data.get("kind") == "interaction":
                iid = data["interaction_id"]
                interaction = self._interactions.get(iid)
                if interaction and interaction.hcp_id == hcp_id:
                    interactions.append(interaction)

        # Open commitments & objections (dict-based, O(1) each)
        open_commitments = [
            c for c in self._commitments.values()
            if c.hcp_id == hcp_id and c.status == "open"
        ]
        open_objections = [
            o for o in self._objections.values()
            if o.hcp_id == hcp_id and o.status == "open"
        ]

        # Products discussed across all interactions for this HCP
        products_discussed_ids: list[str] = []
        seen: set[str] = set()
        for ix in interactions:
            for pid in ix.products_discussed:
                if pid not in seen:
                    seen.add(pid)
                    products_discussed_ids.append(pid)

        # Products carried by the rep that covers this HCP — graph traversal
        products_carried: list[str] = []
        for rep_id, hcp_ids in self._rep_hcp_ids.items():
            if hcp_id in hcp_ids:
                products_carried = list(self._rep_product_ids.get(rep_id, []))
                break

        # Associated account context — pull in via graph: HCP -> account -> barrier/insight
        accounts: list[Account] = []
        barriers: list[str] = []
        insights: list[str] = []
        barrier_nodes: list[dict] = []
        seen_b: set[str] = set()
        seen_i: set[str] = set()
        if f"hcp:{hcp_id}" in self._graph:
            for _, acct_node, d in self._graph.out_edges(f"hcp:{hcp_id}", data=True):
                if d.get("rel") != "affiliated_with":
                    continue
                acct = self._accounts.get(self._graph.nodes[acct_node].get("account_id"))
                if acct:
                    accounts.append(acct)
                # traverse account -> barrier/insight nodes
                for _, n, ed in self._graph.out_edges(acct_node, data=True):
                    nd = self._graph.nodes[n]
                    if ed.get("rel") == "has_barrier" and nd["text"] not in seen_b:
                        seen_b.add(nd["text"])
                        barriers.append(nd["text"])
                        barrier_nodes.append({
                            "id": n, "text": nd["text"],
                            "category": nd.get("category") or categorize_barrier(nd["text"]),
                            "code": nd.get("code") or _extract_code(nd["text"]),
                            "source": nd.get("source", "seed"),
                            "needs_followup": bool(nd.get("needs_followup", False)),
                            "turn": nd.get("turn"),
                        })
                    elif ed.get("rel") == "has_insight" and nd["text"] not in seen_i:
                        seen_i.add(nd["text"])
                        insights.append(nd["text"])

        return HCPContext(
            hcp=hcp,
            interactions=interactions,
            open_commitments=open_commitments,
            open_objections=open_objections,
            # display/LLM-facing -> use brand NAMES, never raw ids (avoid leaks)
            products_discussed=[
                self._products[p].name if p in self._products else p
                for p in products_discussed_ids
            ],
            products_carried=[
                self._products[p].name if p in self._products else p
                for p in products_carried
            ],
            segment=hcp.segment,
            accounts=accounts,
            account_barriers=barriers,
            account_insights=insights,
            account_barrier_nodes=barrier_nodes,
        )

    # ------------------------------------------------------------------
    # GraphStore — mutation helpers
    # ------------------------------------------------------------------

    def add_interaction(self, interaction: Interaction) -> None:  # noqa: D102
        self._interactions[interaction.id] = interaction
        self._graph.add_node(
            f"interaction:{interaction.id}",
            kind="interaction",
            interaction_id=interaction.id,
        )
        if f"hcp:{interaction.hcp_id}" in self._graph:
            self._graph.add_edge(
                f"interaction:{interaction.id}",
                f"hcp:{interaction.hcp_id}",
                rel="with",
            )
        for pid in interaction.products_discussed:
            if f"product:{pid}" in self._graph:
                self._graph.add_edge(
                    f"interaction:{interaction.id}",
                    f"product:{pid}",
                    rel="discussed",
                )

    def open_commitment(self, commitment: Commitment) -> None:  # noqa: D102
        # Reject a near-duplicate of a promise already OPEN for this HCP. Exact-id dedup alone
        # let the rolling extractor's re-phrasings of one promise pile up as separate
        # commitments, each resurfacing as its own continuity follow-up next visit.
        if _near_duplicate(commitment.text, (
                c.text for c in self._commitments.values()
                if c.hcp_id == commitment.hcp_id and c.status == "open"
                and c.id != commitment.id)):
            return
        self._commitments[commitment.id] = commitment
        self._graph.add_node(
            f"commitment:{commitment.id}",
            kind="commitment",
            commitment_id=commitment.id,
        )
        if f"hcp:{commitment.hcp_id}" in self._graph:
            self._graph.add_edge(
                f"commitment:{commitment.id}",
                f"hcp:{commitment.hcp_id}",
                rel="for_hcp",
            )

    def close_commitment(self, commitment_id: str) -> None:  # noqa: D102
        if commitment_id in self._commitments:
            c = self._commitments[commitment_id]
            self._commitments[commitment_id] = c.model_copy(
                update={"status": "closed"}
            )

    def add_objection(self, objection: Objection) -> None:  # noqa: D102
        if _near_duplicate(objection.text, (
                o.text for o in self._objections.values()
                if o.hcp_id == objection.hcp_id and o.status == "open"
                and o.id != objection.id)):
            return
        self._objections[objection.id] = objection
        self._graph.add_node(
            f"objection:{objection.id}",
            kind="objection",
            objection_id=objection.id,
        )
        if f"hcp:{objection.hcp_id}" in self._graph:
            self._graph.add_edge(
                f"objection:{objection.id}",
                f"hcp:{objection.hcp_id}",
                rel="raised_by",
            )

    def address_objection(self, objection_id: str) -> None:  # noqa: D102
        if objection_id in self._objections:
            o = self._objections[objection_id]
            self._objections[objection_id] = o.model_copy(
                update={"status": "addressed"}
            )

    # ------------------------------------------------------------------
    # Live enrichment — write new account barriers/insights mid-call (§E1/E3)
    # ------------------------------------------------------------------

    def account_for_hcp(self, hcp_id: str) -> Optional[str]:
        """Return the (first) account id this HCP is affiliated with, or None."""
        with self._lock:
            node = f"hcp:{hcp_id}"
            if node not in self._graph:
                return None
            for _, acct_node, d in self._graph.out_edges(node, data=True):
                if d.get("rel") == "affiliated_with":
                    return self._graph.nodes[acct_node].get("account_id")
        return None

    def add_barrier(self, account_id: str, text: str, *, category: Optional[str] = None,
                    code: Optional[str] = None, source: str = "in_call",
                    turn: Optional[int] = None, needs_followup: bool = True) -> Optional[str]:
        """Idempotent upsert of an account barrier node.

        Dedup is by content slug, so re-adding the same text never duplicates the node
        (monotonic). Returns the node id **only when a NEW node was created**; returns None
        if the text/account is unknown OR the barrier already exists (seeded or added
        earlier this call). That "already exists -> None" is what keeps the agent from
        re-flagging and repeating a topic it has already covered.
        """
        text = (text or "").strip()
        if not text:
            return None
        with self._lock:
            anode = f"account:{account_id}"
            if anode not in self._graph:
                return None
            bn = _slug("barrier", text)
            if bn in self._graph:
                return None  # exact duplicate -> no node, no re-flag (no-repeat)
            # semantic dedup: skip if a near-identical barrier already exists on this account
            # (same issue, different paraphrase from the extractor).
            ntext = _norm_barrier(text)
            for _, en, ed in self._graph.out_edges(anode, data=True):
                if ed.get("rel") == "has_barrier":
                    other = _norm_barrier(self._graph.nodes[en].get("text", ""))
                    if other and fuzz.token_set_ratio(ntext, other) >= _BARRIER_DEDUP_RATIO:
                        return None  # semantic duplicate -> reuse the existing node
            self._graph.add_node(
                bn, kind="barrier", text=text,
                category=category or categorize_barrier(text),
                code=code or _extract_code(text),
                source=source, turn=turn, needs_followup=bool(needs_followup),
            )
            self._graph.add_edge(anode, bn, rel="has_barrier")
            acct = self._accounts.get(account_id)
            if acct is not None and text not in acct.barriers:
                acct.barriers.append(text)
            return bn

    def add_insight(self, account_id: str, text: str, *, source: str = "in_call",
                    turn: Optional[int] = None) -> Optional[str]:
        """Idempotent upsert of an account insight node (dedup by content slug)."""
        text = (text or "").strip()
        if not text:
            return None
        with self._lock:
            anode = f"account:{account_id}"
            if anode not in self._graph:
                return None
            inn = _slug("insight", text)
            if inn in self._graph:
                return inn
            self._graph.add_node(inn, kind="insight", text=text, source=source, turn=turn)
            self._graph.add_edge(anode, inn, rel="has_insight")
            acct = self._accounts.get(account_id)
            if acct is not None and text not in acct.insights:
                acct.insights.append(text)
            return inn

    def mark_followups_done(self, node_ids) -> None:
        """Clear needs_followup once the agent has raised them (so it won't re-probe)."""
        with self._lock:
            for nid in node_ids:
                if nid in self._graph:
                    self._graph.nodes[nid]["needs_followup"] = False

    # ------------------------------------------------------------------
    # GraphStore — master-list queries
    # ------------------------------------------------------------------

    def products(self) -> list[Product]:  # noqa: D102
        return list(self._products.values())

    def products_for_hcp(self, hcp_id: str) -> list[Product]:
        """Products relevant to this HCP by disease_group match — the graph relation between
        HCP and product. Drives which product's predefined follow-ups the bot walks."""
        hcp = self._hcps.get(hcp_id)
        if hcp is None:
            return []
        dgs = {d for d in (getattr(hcp, "disease_groups", None) or []) if d}
        if not dgs:
            return []
        return [p for p in self._products.values()
                if p.disease_group and p.disease_group in dgs]

    def get_product_stage(self, hcp_id: str, product: str) -> str:
        """This HCP x product's position in the product's query graph (see query_graph.py).
        Persisted BETWEEN visits, so the next call re-enters at the open gate rather than
        restarting the checklist. '' == first contact."""
        return self._product_stage.get((hcp_id, product), "")

    def set_product_stage(self, hcp_id: str, product: str, stage: str) -> None:
        """Record the stage. In-call this tracks the live position; the authoritative commit
        is the end-of-call writeback (off the latency path)."""
        if stage:
            self._product_stage[(hcp_id, product)] = stage

    def get_visit_state(self, hcp_id: str, product: str) -> dict:
        """What the last call left on file for this HCP x product ({} = first contact). The document is written by the
        dialogue core; the store only keeps and persists it."""
        return dict(self._visit_state.get((hcp_id, product)) or {})

    def set_visit_state(self, hcp_id: str, product: str, state: dict) -> None:
        """Replace the state of play (end-of-call write-back). An empty document clears it."""
        if state:
            self._visit_state[(hcp_id, product)] = dict(state)
        else:
            self._visit_state.pop((hcp_id, product), None)

    def rep_role(self) -> str:
        """The hot-loaded rep's ROLE (OS | IS | OCE | MSL ...). Selects which of a product's
        per-role query graphs this call walks."""
        return getattr(self._rep, "role", "") or ""

    def rep_name(self) -> str:
        """The hot-loaded rep's display name (the graph is warmed per rep) — used to greet
        the rep by name when the bot opens the call."""
        return getattr(self._rep, "name", "") or ""

    def hcps_for_rep(self, rep_id: str) -> list[HCP]:  # noqa: D102
        hcp_ids = self._rep_hcp_ids.get(rep_id, [])
        return [self._hcps[hid] for hid in hcp_ids if hid in self._hcps]

    def get_cached_agenda(self, hcp_id: str) -> list[AgendaItem]:  # noqa: D102
        return list(self._cached_agendas.get(hcp_id, []))

    def set_cached_agenda(self, hcp_id: str, items: list[AgendaItem]) -> None:  # noqa: D102
        self._cached_agendas[hcp_id] = list(items)

    # ------------------------------------------------------------------
    # Introspection — export the working-set graph for visualization
    # ------------------------------------------------------------------

    def export_graph(self) -> dict:
        with self._lock:
            return self._export_graph_locked()

    def _export_graph_locked(self) -> dict:
        """Export nodes + edges of the in-memory working set (for the demo UI).

        Returns ``{"nodes": [{id, kind, label, text?}], "edges": [{source, target, rel}]}``.
        Labels resolve to human names (HCP/account/product) or the verbatim text
        (barrier/insight/commitment/objection); ids are the graph's own node ids.
        """
        nodes: list[dict] = []
        for node_id, data in self._graph.nodes(data=True):
            kind = data.get("kind", "node")
            label, text = node_id, None
            if kind == "rep":
                label = getattr(self._rep, "name", None) or data.get("rep_id", node_id)
            elif kind == "hcp":
                hcp = self._hcps.get(data.get("hcp_id"))
                label = getattr(hcp, "name", None) or data.get("hcp_id", node_id)
            elif kind == "product":
                p = self._products.get(data.get("product_id"))
                label = getattr(p, "name", None) or data.get("product_id", node_id)
            elif kind == "account":
                a = self._accounts.get(data.get("account_id"))
                label = getattr(a, "name", None) or data.get("account_id", node_id)
            elif kind in ("barrier", "insight"):
                text = data.get("text", "")
                label = text
            elif kind == "interaction":
                label = "visit"
            elif kind == "commitment":
                c = self._commitments.get(data.get("commitment_id"))
                text = getattr(c, "text", None)
                label = text or "commitment"
            elif kind == "objection":
                o = self._objections.get(data.get("objection_id"))
                text = getattr(o, "text", None)
                label = text or "objection"
            node = {"id": node_id, "kind": kind, "label": label}
            if text is not None:
                node["text"] = text
            for k in ("category", "code", "source", "needs_followup", "turn"):
                if k in data and data[k] is not None:
                    node[k] = data[k]
            nodes.append(node)

        edges = [
            {"source": u, "target": v, "rel": d.get("rel", "")}
            for u, v, d in self._graph.edges(data=True)
        ]
        return {"nodes": nodes, "edges": edges}

    # ------------------------------------------------------------------
    # StorePersistence — snapshot & load
    # ------------------------------------------------------------------

    def to_state(self) -> dict:
        """Serialise all state to a plain JSON-able dict (loss-free).

        This is the backend-neutral state document. ``snapshot`` (file) and the
        SQL backends (`sql_store.SqlGraphStore`) both persist exactly this dict,
        so durable storage is pluggable behind a single representation (§18).
        """
        with self._lock:
            return {
                "rep": self._rep.model_dump() if self._rep else None,
                "hcps": {hid: h.model_dump() for hid, h in self._hcps.items()},
                "products": {pid: p.model_dump() for pid, p in self._products.items()},
                "interactions": {iid: i.model_dump() for iid, i in self._interactions.items()},
                "commitments": {cid: c.model_dump() for cid, c in self._commitments.items()},
                "objections": {oid: o.model_dump() for oid, o in self._objections.items()},
                "accounts": {aid: a.model_dump() for aid, a in self._accounts.items()},
                "cached_agendas": {
                    hid: [item.model_dump() for item in items]
                    for hid, items in self._cached_agendas.items()
                },
                "rep_hcp_ids": self._rep_hcp_ids,
                "rep_product_ids": self._rep_product_ids,
                # cross-visit state. Tuple keys are not JSON, so they are joined - see _pair_key / _split_pair.
                # (Before this, the stage written at the end of EVERY call was silently dropped on reload.)
                "product_stage": {_pair_key(k): v for k, v in self._product_stage.items()},
                "visit_state": {_pair_key(k): v for k, v in self._visit_state.items()},
            }

    def snapshot(self, path: str) -> None:  # noqa: D102
        """Serialise all state to a JSON file (loss-free round-trip)."""
        Path(path).write_text(json.dumps(self.to_state(), default=str), encoding="utf-8")

    def load(self, path: str) -> None:  # noqa: D102
        """Restore all state from a JSON snapshot file (inverse of snapshot)."""
        self.from_state(json.loads(Path(path).read_text(encoding="utf-8")))

    def from_state(self, raw: dict) -> None:
        """Rebuild all dicts & the graph from a state document (inverse of to_state)."""
        # Reconstruct dicts & graph from scratch
        self._graph = nx.DiGraph()
        self._hcps = {}
        self._products = {}
        self._interactions = {}
        self._commitments = {}
        self._objections = {}
        self._accounts = {}
        self._cached_agendas = {}
        self._product_stage = {_split_pair(k): v for k, v in (raw.get("product_stage") or {}).items()}
        self._visit_state = {_split_pair(k): v for k, v in (raw.get("visit_state") or {}).items()}
        self._rep_hcp_ids = {}
        self._rep_product_ids = {}
        self._rep = None

        if raw.get("rep"):
            self._rep = Rep.model_validate(raw["rep"])

        self._rep_hcp_ids = {k: list(v) for k, v in raw.get("rep_hcp_ids", {}).items()}
        self._rep_product_ids = {
            k: list(v) for k, v in raw.get("rep_product_ids", {}).items()
        }

        for pid, pdata in raw.get("products", {}).items():
            p = Product.model_validate(pdata)
            self._products[pid] = p
            self._graph.add_node(f"product:{pid}", kind="product", product_id=pid)

        for aid, adata in raw.get("accounts", {}).items():
            a = Account.model_validate(adata)
            self._accounts[aid] = a
            self._graph.add_node(f"account:{aid}", kind="account", account_id=aid)
            for b in a.barriers:
                bn = _slug("barrier", b)
                self._graph.add_node(bn, kind="barrier", text=b)
                self._graph.add_edge(f"account:{aid}", bn, rel="has_barrier")
            for ins in a.insights:
                inn = _slug("insight", ins)
                self._graph.add_node(inn, kind="insight", text=ins)
                self._graph.add_edge(f"account:{aid}", inn, rel="has_insight")

        for hid, hdata in raw.get("hcps", {}).items():
            hcp = HCP.model_validate(hdata)
            self._hcps[hid] = hcp
            self._graph.add_node(f"hcp:{hid}", kind="hcp", hcp_id=hid)
            for aid in hcp.account_ids:
                if f"account:{aid}" in self._graph:
                    self._graph.add_edge(f"hcp:{hid}", f"account:{aid}", rel="affiliated_with")

        for iid, idata in raw.get("interactions", {}).items():
            ix = Interaction.model_validate(idata)
            self._interactions[iid] = ix
            self._graph.add_node(
                f"interaction:{iid}", kind="interaction", interaction_id=iid
            )
            if f"hcp:{ix.hcp_id}" in self._graph:
                self._graph.add_edge(f"interaction:{iid}", f"hcp:{ix.hcp_id}", rel="with")
            for pid in ix.products_discussed:
                if f"product:{pid}" in self._graph:
                    self._graph.add_edge(
                        f"interaction:{iid}", f"product:{pid}", rel="discussed"
                    )

        for cid, cdata in raw.get("commitments", {}).items():
            c = Commitment.model_validate(cdata)
            self._commitments[cid] = c
            self._graph.add_node(
                f"commitment:{cid}", kind="commitment", commitment_id=cid
            )
            if f"hcp:{c.hcp_id}" in self._graph:
                self._graph.add_edge(
                    f"commitment:{cid}", f"hcp:{c.hcp_id}", rel="for_hcp"
                )

        for oid, odata in raw.get("objections", {}).items():
            o = Objection.model_validate(odata)
            self._objections[oid] = o
            self._graph.add_node(
                f"objection:{oid}", kind="objection", objection_id=oid
            )
            if f"hcp:{o.hcp_id}" in self._graph:
                self._graph.add_edge(
                    f"objection:{oid}", f"hcp:{o.hcp_id}", rel="raised_by"
                )

        for hid, agenda_list in raw.get("cached_agendas", {}).items():
            self._cached_agendas[hid] = [
                AgendaItem.model_validate(item) for item in agenda_list
            ]

        # Rebuild rep node and edges
        if self._rep:
            rep = self._rep
            self._graph.add_node(f"rep:{rep.id}", kind="rep", rep_id=rep.id)
            for pid in rep.product_ids:
                if f"product:{pid}" in self._graph:
                    self._graph.add_edge(
                        f"rep:{rep.id}", f"product:{pid}", rel="carries"
                    )
            for hid in rep.hcp_ids:
                if f"hcp:{hid}" in self._graph:
                    self._graph.add_edge(f"rep:{rep.id}", f"hcp:{hid}", rel="covers")
