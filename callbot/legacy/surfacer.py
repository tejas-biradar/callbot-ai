"""GraphContextSurfacer — entity/access-triggered barrier/insight surfacing (no LLM).

When the rep mentions a carried brand OR raises an access/formulary topic, traverse
the graph (HCP -> account -> barriers/insights) and surface the most relevant
not-yet-raised account barrier in-flow. Barriers are account-level access issues, so
they're surfaced when the rep discusses any brand at that account or any access topic —
not only when the barrier text literally names the brand. Raised once (no repeat).
"""

from __future__ import annotations

import re
from typing import Optional

from callbot.interfaces import ContextSurfacer
from callbot.models import CallSession, SurfacedContext, fact_id
from callbot.registry import register

_ACCESS_RE = re.compile(
    r"(formular|p\s*&\s*t|prior[\s\-]?auth|340b|coverage|reimburs|committee|"
    r"step[\s\-]?(therapy|edit)|payer|pathway|\baccess\b)",
    re.IGNORECASE,
)
_WORD = re.compile(r"[a-z0-9]+")


_PROMISE_PREFIXES = ("rep will ", "rep to ", "will ", "to ")


def _as_promise(text: str) -> str:
    """Turn a stored commitment ("Rep will follow up on the dossier") into something that
    reads after "you'd" ("follow up on the dossier").

    Commitments are stored third-person, so splicing them raw produced "Last time you noted
    you'd Rep will follow up on the dossier" - ungrammatical in the phrasing prompt, and
    spoken VERBATIM by the deterministic fallback phraser when the live model stalls."""
    t = (text or "").strip()
    low = t.lower()
    for p in _PROMISE_PREFIXES:
        if low.startswith(p):
            t = t[len(p):].lstrip() or t
            break
    # mid-sentence now, so drop a stray leading capital (but keep acronyms: OCE, P&T, 340B)
    first = t.split(" ", 1)[0]
    if first and first[:2] != first[:2].upper():
        t = t[0].lower() + t[1:]
    return t


@register("graph", ContextSurfacer)
class GraphContextSurfacer(ContextSurfacer):
    def __init__(self, warmer) -> None:  # warmer: GraphWarmer (duck-typed)
        self._warmer = warmer

    def facts(self, session: CallSession) -> set[str]:
        try:
            store, _r, _ = self._warmer.get(session.rep_id)
            ctx = store.get_hcp_context(session.hcp_id)
        except Exception:
            return set()
        return set(ctx.account_barriers) | set(ctx.account_insights)

    def _mentioned_products(self, store, utterance: str) -> list:
        ul = utterance.lower()
        hits = []
        for p in store.products():
            names = [p.name.lower()] + [a.lower() for a in p.aliases]
            if any(n and n in ul for n in names):
                hits.append(p)
        return hits

    def mentioned_products(self, session: CallSession, utterance: str) -> list[str]:
        """Graph-resolved product names the rep just named — used by IDENTIFY to pin down
        the product (agenda differs by product). Empty on any miss/error."""
        try:
            store, _r, _ = self._warmer.get(session.rep_id)
        except Exception:
            return []
        return [p.name for p in self._mentioned_products(store, utterance)]

    def products_for_hcp(self, session: CallSession) -> list[dict]:
        """The product(s) relevant to this HCP (by disease_group, via the graph) + their
        predefined discussion topics. Used by IDENTIFY to propose/confirm the product."""
        try:
            store, _r, _ = self._warmer.get(session.rep_id)
            prods = store.products_for_hcp(session.hcp_id)
        except Exception:
            return []
        role = store.rep_role() if hasattr(store, "rep_role") else ""
        out: list[dict] = []
        for p in prods:
            graph = p.graph_for_role(role) if hasattr(p, "graph_for_role") else {}
            out.append({
                "name": p.name,
                "followups": list(getattr(p, "followups", []) or []),
                # the stage-gated tree for THIS rep's role (empty -> walk the flat checklist)
                "query_graph": dict(graph or {}),
                "role": role,
                # where THIS HCP is in that tree, from the previous visit ('' = first contact)
                "stage": store.get_product_stage(session.hcp_id, p.name),
            })
        return out

    def hcp_name(self, session: CallSession) -> str:
        """The HCP this call is logging for (a pure store read)."""
        try:
            store, _r, _ = self._warmer.get(session.rep_id)
            return str(store.get_hcp_context(session.hcp_id).hcp.name or "")
        except Exception:
            return ""

    def set_product_stage(self, session: CallSession, product: str, stage: str) -> None:
        """Persist the HCP x product stage reached (cross-visit continuity)."""
        try:
            store, _r, _ = self._warmer.get(session.rep_id)
            store.set_product_stage(session.hcp_id, product, stage)
        except Exception:
            pass

    def continuity_followups(self, session: CallSession, limit: int = 3) -> list[str]:
        """Cross-visit CONTINUITY: open commitments and objections from PRIOR calls with this
        HCP, as topics to follow up on this visit ('last time ... any update?'). This is what
        makes the bot pick up the thread — sourced from the persistent discussion graph."""
        try:
            store, _r, _ = self._warmer.get(session.rep_id)
            ctx = store.get_hcp_context(session.hcp_id)
        except Exception:
            return []
        out: list[str] = []
        for c in (ctx.open_commitments or []):
            out.append(f"Last time you noted you'd {_as_promise(c.text)} — any update on that?")
        for o in (ctx.open_objections or []):
            out.append(f"Last visit, {ctx.hcp.name} raised: {o.text} — has that moved at all?")
        return out[:limit]

    def continuity_facts(self, session: CallSession, limit: int = 2) -> list[str]:
        """The same cross-visit continuity as `continuity_followups`, but as STATEMENTS to lead
        into a question with, not questions in their own right. Used for tree-driven products,
        where a continuity item asked as its own turn misaligns the walk."""
        try:
            store, _r, _ = self._warmer.get(session.rep_id)
            ctx = store.get_hcp_context(session.hcp_id)
        except Exception:
            return []
        out: list[str] = []
        for c in (ctx.open_commitments or []):
            out.append(f"Last visit you planned to {_as_promise(c.text)}")
        for o in (ctx.open_objections or []):
            out.append(f"Last visit {ctx.hcp.name} raised {o.text}")
        return out[:limit]

    def recap_facts(self, session: CallSession) -> dict:
        """Captured context for an on-demand recall/summary (what was discussed)."""
        out = {"in_call_barriers": [], "account_barriers": [], "open_commitments": []}
        try:
            store, _r, _ = self._warmer.get(session.rep_id)
            ctx = store.get_hcp_context(session.hcp_id)
        except Exception:
            return out
        for n in (ctx.account_barrier_nodes or []):
            key = "in_call_barriers" if n.get("source") == "in_call" else "account_barriers"
            out[key].append(n["text"])
        out["open_commitments"] = [c.text for c in ctx.open_commitments]
        return out

    def already_known(self, session: CallSession, utterance: str) -> Optional[str]:
        """Return the text of a barrier the rep is RE-raising that was already discussed
        this call (surfaced/raised, or an in-call fact already followed up) — so the agent
        can show it remembers instead of re-probing. None if nothing already-known matches."""
        try:
            store, _r, _ = self._warmer.get(session.rep_id)
            ctx = store.get_hcp_context(session.hcp_id)
        except Exception:
            return None
        uw = set(_WORD.findall(utterance.lower()))
        if not uw:
            return None
        best, best_ov = None, 0
        for n in (ctx.account_barrier_nodes or []):
            # only facts captured FROM this conversation and already followed up — i.e.
            # "remember what we just discussed" (not seeded account context).
            already = n.get("source") == "in_call" and not n.get("needs_followup")
            if not already:
                continue
            ov = len(set(_WORD.findall(n["text"].lower())) & uw)
            if ov >= 2 and ov > best_ov:  # meaningful overlap with a known barrier
                best, best_ov = n["text"], ov
        return best

    def surface(self, session: CallSession, utterance: str) -> Optional[SurfacedContext]:
        try:
            store, _r, _ = self._warmer.get(session.rep_id)
            ctx = store.get_hcp_context(session.hcp_id)
        except Exception:
            return None

        # (E2) FOLLOW-UP priority: a fact we just captured FROM the conversation (an
        # in-call barrier still flagged needs_followup, not yet raised) is surfaced as a
        # grounded follow-up — and fires even without a fresh entity mention, because the
        # rep already provided the hook. We clear the flag so it's asked exactly once.
        fresh = [n for n in (ctx.account_barrier_nodes or [])
                 if n.get("source") == "in_call" and n.get("needs_followup")
                 and fact_id(n["text"]) not in session.raised_context_ids]
        if fresh:
            fresh.sort(key=lambda n: (n.get("turn") or 0), reverse=True)
            n = fresh[0]
            try:
                store.mark_followups_done([n["id"]])
            except Exception:
                pass
            return SurfacedContext(id=fact_id(n["text"]), kind="followup", text=n["text"],
                                   category=n.get("category", ""), node_id=n["id"])

        barriers = [b for b in ctx.account_barriers
                    if fact_id(b) not in session.raised_context_ids]
        insights = [i for i in ctx.account_insights
                    if fact_id(i) not in session.raised_context_ids]
        if not barriers and not insights:
            return None

        mentioned = self._mentioned_products(store, utterance)
        access = bool(_ACCESS_RE.search(utterance))
        if not mentioned and not access:
            return None
        _cat_by_text = {b["text"]: b.get("category", "") for b in (ctx.account_barrier_nodes or [])}

        uw = set(_WORD.findall(utterance.lower()))

        def references(text: str) -> bool:
            tl = text.lower()
            return any(n and n in tl
                       for p in mentioned
                       for n in [p.name.lower()] + [a.lower() for a in p.aliases])

        def overlap(text: str) -> int:
            return len(set(_WORD.findall(text.lower())) & uw)

        cands = [("barrier", b) for b in barriers] + [("insight", i) for i in insights]
        # rank: barrier explicitly references a mentioned brand > token overlap > barriers first
        cands.sort(key=lambda kt: (references(kt[1]), overlap(kt[1]), kt[0] == "barrier"),
                   reverse=True)
        kind, text = cands[0]
        cat = _cat_by_text.get(text, "") if kind == "barrier" else ""
        return SurfacedContext(id=fact_id(text), kind=kind, text=text, category=cat)
