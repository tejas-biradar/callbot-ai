"""QA suite — run one of 20 diverse role/account/scenario conversations end to end
and print a transcript + per-turn response times + summary checks, for QA.

    python -m callbot.legacy.tools.qa_suite <idx>        # idx 0..19

Uses the real pipeline (grounded gpt-5 agenda, entity surfacing, domain handling,
AE fail-open, SLM phrasing). §4a background reasoning is OFF here for cost/determinism
(it's validated separately). Scenarios span OS (Heme/Darzalex/Tecvayli/Talvey) and
IS (Tremfya) reps, barrier-rich and clean accounts, and varied conversation themes.
"""

from __future__ import annotations

import sys
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from callbot.legacy.tools.qa_cli import _bot_prompt, _safe_propose, _stream
from callbot.config import Settings
from callbot.container import build_system
from callbot.data.jnj import build_jnj_dataset
from callbot.legacy.incall_reasoner import LLMInCallReasoner
from callbot.llm.factory import build_llm_from_settings
from callbot.models import AEEvent, CallSession, SlotSchema, SlotState, Turn
from callbot.legacy.session import apply_rolling_interaction


def _safe_extract(extractor, transcript_text, hcp_id, rep_id):
    """Background rolling extraction (off the latency path); None on failure."""
    try:
        return extractor.extract(transcript_text, hcp_id, rep_id, SlotSchema.default())
    except Exception:
        return None


# ---- themes (parameterised by brand) ----------------------------------------

def theme_full(b):
    return [
        "Hi, just wrapped up the visit.",
        f"We spent a lot of time on {b} today.",
        f"I left 6 samples of {b}.",
        "She is still a bit hesitant about switching though.",
        "A patient mentioned a rash after starting the therapy.",
        "Traffic was brutal getting to the parking garage.",
        "I will send the comparison dossier next week.",
        "Overall a positive visit.",
    ]


def theme_access(b):
    return [
        "Hey, finished with the doctor.",
        f"The {b} P&T review came up again.",
        "They want comparative outcomes data before the committee meets.",
        "Pharmacy flagged the 340B acquisition cost issue.",
        f"I left a few {b} samples.",
        "I'll prepare the formulary dossier next week.",
        "Good visit overall.",
    ]


def theme_unnamed(b):
    return [
        "Hi, just got out of the visit.",
        "The committee wants more outcomes data before adding it to formulary.",
        "She had concerns about cost and coverage.",
        f"We did discuss {b} briefly.",
        "A patient reported some nausea after the dose.",
        "I'll follow up next week.",
        "Positive overall.",
    ]


def theme_ae(b):
    return [
        "Hello, wrapped up the call.",
        f"We reviewed {b} in depth.",
        "A patient developed a rash and some swelling after the dose.",
        "Another one mentioned bad headaches.",
        f"I left {b} samples.",
        "She seemed satisfied overall.",
    ]


def theme_offdomain(b):
    return [
        "Hi there, done with the visit.",
        "My car nearly broke down on the way over.",
        f"Anyway, we talked about {b}.",
        "Can you also book my lunch reservation for tomorrow?",
        "She raised a concern about the side-effect profile.",
        f"Left some {b} samples.",
        "Overall it went fine.",
    ]


THEMES = [theme_full, theme_access, theme_unnamed, theme_ae, theme_offdomain]


def build_scenarios() -> list[dict]:
    ds = build_jnj_dataset()
    brand_name = {b.id: b.name for b in ds.brands}
    barrier_accts = {a.id for a in ds.accounts if a.barriers}
    hcp_by = {h.id: h for h in ds.hcps}

    def hcp_for(rep, want_barrier):
        for hid in rep.hcp_ids:
            h = hcp_by[hid]
            has_b = any(aid in barrier_accts for aid in h.account_ids)
            if has_b == want_barrier:
                return hid
        return rep.hcp_ids[0] if rep.hcp_ids else None

    os_reps = [r for r in ds.reps if r.role == "OS" and r.hcp_ids]
    is_reps = [r for r in ds.reps if r.role == "IS" and r.hcp_ids]
    pool = [(r, "OS") for r in os_reps] + [(r, "IS") for r in is_reps]

    scns: list[dict] = []
    i = 0
    while len(scns) < 20 and pool:
        rep, role = pool[i % len(pool)]
        want_barrier = (i % 2 == 0)
        hid = hcp_for(rep, want_barrier)
        if hid is None:
            i += 1
            continue
        if role == "OS":
            carried = [brand_name[p] for p in rep.product_ids if p in brand_name]
            brand = carried[i % len(carried)] if carried else "Darzalex"
        else:
            brand = "Tremfya"
        theme = THEMES[i % len(THEMES)]
        scns.append({
            "name": f"{role}/{rep.id}/{hid}/{theme.__name__}/{'barrier' if want_barrier else 'clean'}/{brand}",
            "rep_id": rep.id, "hcp_id": hid, "brand": brand, "script": theme(brand),
        })
        i += 1
    return scns


def _stats(xs):
    if not xs:
        return "n/a"
    s = sorted(xs)
    return f"mean {sum(xs)/len(xs):,.0f} | p50 {s[len(s)//2]:,.0f} | max {max(xs):,.0f}"


def run_scenario(idx: int) -> None:
    scns = build_scenarios()
    if idx < 0 or idx >= len(scns):
        raise SystemExit(f"idx must be 0..{len(scns)-1}")
    scn = scns[idx]

    settings = Settings()  # read .env: §4a in-call reasoning + rolling extraction ON
    s = build_system(settings)
    store, _retr, _ = s.warmer.get(scn["rep_id"])
    ctx = store.get_hcp_context(scn["hcp_id"])
    t0 = time.perf_counter()
    agenda = store.get_cached_agenda(scn["hcp_id"]) or s.agenda_generator.generate(ctx)
    agenda_ms = (time.perf_counter() - t0) * 1000
    store.set_cached_agenda(scn["hcp_id"], agenda)
    sess = CallSession(id=f"qa{idx}", hcp_id=scn["hcp_id"], rep_id=scn["rep_id"],
                       slot_state=SlotState.fresh(), agenda=agenda)

    # Realistic background lanes (both OFF the per-turn latency path):
    #   §4a in-call reasoning — proposes during the (simulated) gap between turns,
    #     consumed at the start of the next turn; the dialogue manager honors it
    #     (relevance-gated). The wait simulates the human gap and is NOT counted in
    #     the per-turn first-token/full latency (measured only around _stream).
    #   Rolling extraction — every N turns, re-extracts in the background and folds the
    #     authoritative log into slot_state/covered (refreshes the agenda thread).
    reasoner = None
    if settings.incall_reasoning_enabled and settings.provider_for("incall") != "mock":
        reasoner = LLMInCallReasoner(build_llm_from_settings(settings, "incall"))
    rolling_on = bool(getattr(settings, "rolling_extraction_enabled", False))
    roll_n = max(1, int(getattr(settings, "rolling_extraction_every_n", 3)))
    executor = ThreadPoolExecutor(max_workers=2) if (reasoner or rolling_on) else None
    prop_fut = None       # §4a proposal future (computed last turn, consumed this turn)
    extract_fut = None    # rolling extraction future

    print("=" * 80)
    print(f"SCENARIO {idx}: {scn['name']}")
    print(f"  HCP={scn['hcp_id']} ({ctx.hcp.specialty})  brand-focus={scn['brand']}")
    print(f"  account barriers: {ctx.account_barriers or 'none'}")
    print(f"  account insights: {ctx.account_insights or 'none'}")
    print(f"  [one-time agenda gen ({settings.large_model_id}, off hot path): {agenda_ms:,.0f} ms]")
    print(f"  background lanes: §4a in-call={'ON' if reasoner else 'off'}"
          f"({settings.incall_model_id or settings.large_model_id}) | "
          f"rolling-extract={'ON' if rolling_on else 'off'} every {roll_n} turns"
          f"({settings.extractor_model_id or settings.large_model_id})")
    print("-" * 80)

    recent, ttfts, totals, kinds = [], [], [], []
    n_4a = 0
    for utt in scn["script"]:
        # ---- consume background lanes (off the latency path) ----
        used_4a = False
        if prop_fut is not None:
            try:  # simulate the inter-turn gap during which §4a finishes
                sess.proposal = prop_fut.result(timeout=20)
                used_4a = sess.proposal is not None
            except Exception:
                sess.proposal = None
            prop_fut = None
        rolled = False
        if extract_fut is not None and extract_fut.done():
            try:
                it = extract_fut.result()
            except Exception:
                it = None
            extract_fut = None
            if it is not None:
                apply_rolling_interaction(sess, it)
                sess.rolling_interaction = it
                rolled = True

        sess.transcript.append(Turn(speaker="rep", text=utt))
        a = s.dialogue_manager.process_turn(sess, utt)  # consumes sess.proposal (§4a)
        if used_4a and a.kind in ("SURFACE", "WRAP_UP"):
            n_4a += 1
        else:
            used_4a = False  # proposal was computed but the fast path didn't act on it
        kinds.append(a.kind)
        q = (a.text if a.kind == "SURFACE"
             else (a.agenda_item.phrased_question if a.agenda_item
                   else "confirm everything is captured"))
        avoid = recent[-5:] if a.kind in ("ACKNOWLEDGE", "ACK_CONCERN", "DECLINE", "AE_ACK") else None
        opening = not any(t.speaker == "bot" for t in sess.transcript)
        sysp, userp = _bot_prompt(a.kind, utt, q, avoid=avoid, opening=opening)
        reply, ttft, total = _stream(s.small_llm, s.compliance, sysp, userp)
        if reply in recent:  # exact duplicate -> regenerate once, harder avoid
            sysp, userp = _bot_prompt(a.kind, utt, q, avoid=recent[-8:], opening=opening)
            reply, ttft, total = _stream(s.small_llm, s.compliance, sysp, userp)
        ttfts.append(ttft)
        totals.append(total)
        sess.transcript.append(Turn(speaker="bot", text=reply))
        recent.append(reply)
        # Fail-open safety routing (mirrors the session manager): route on the
        # precise AE_ACK, or on the regex backstop catching one the classifier missed.
        if a.kind == "AE_ACK":
            s.ae_sink.route(AEEvent(id=str(uuid.uuid4()), hcp_id=scn["hcp_id"],
                                    rep_id=scn["rep_id"], session_id=sess.id,
                                    text=utt, source="fast_tripwire"))
        elif s.compliance.detect_adverse_event(utt):
            s.ae_sink.route(AEEvent(id=str(uuid.uuid4()), hcp_id=scn["hcp_id"],
                                    rep_id=scn["rep_id"], session_id=sess.id,
                                    text=utt, source="regex_backstop"))

        # ---- schedule background lanes for the NEXT turn (latency-hidden) ----
        if reasoner is not None and executor is not None:
            ctx_now = store.get_hcp_context(scn["hcp_id"])
            prop_fut = executor.submit(
                _safe_propose, reasoner, sess.model_copy(deep=True), ctx_now
            )
        rep_turns = sum(1 for t in sess.transcript if t.speaker == "rep")
        if (rolling_on and executor is not None and extract_fut is None
                and rep_turns % roll_n == 0):
            ttext = "\n".join(f"{t.speaker.upper()}: {t.text}" for t in sess.transcript)
            extract_fut = executor.submit(
                _safe_extract, s.extractor, ttext, scn["hcp_id"], scn["rep_id"]
            )

        tag = a.kind + (" via §4a" if used_4a else "") + (" +roll" if rolled else "")
        print(f"REP  {utt}")
        print(f"BOT  {reply}")
        print(f"     [{tag}]  first-token {ttft:,.0f} ms | full {total:,.0f} ms\n")

    if executor is not None:
        executor.shutdown(wait=False)

    worst = Counter(recent).most_common(1)[0][1] if recent else 0
    print("-" * 80)
    print(f"turns={len(recent)} unique={len(set(recent))} no_repeat={'PASS' if worst<=1 else 'FAIL'}")
    print(f"kinds={dict(Counter(kinds))}")
    print(f"AE_routed={len(s.ae_sink.events)}  §4a_proposals_acted_on={n_4a}")
    print(f"response first-token ms: {_stats(ttfts)}")
    print(f"response full ms:        {_stats(totals)}")
    print("=" * 80)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if len(sys.argv) < 2:
        scns = build_scenarios()
        for i, sc in enumerate(scns):
            print(f"{i:2d}  {sc['name']}")
        return
    run_scenario(int(sys.argv[1]))


if __name__ == "__main__":
    main()
