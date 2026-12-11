"""Real live multi-turn use case exercising BOTH models end to end.

Division of labour (the two-speed design):
  * LARGE LLM  — generates the history-grounded agenda (slow path) AND extracts
                 the structured interaction at writeback.
  * SMALL SLM  — phrases every bot turn live, conditioned on the conversation so
                 far + the rep's last utterance + the selected next question.

The dialogue manager (fast, no-LLM) still does matching, slot tracking, and
question selection; the SLM only renders the chosen action into natural speech.

Run:  python -m callbot.legacy.tools.live_demo            # auto-picks richest-history HCP
      python -m callbot.legacy.tools.live_demo --hcp hcp_chen
Requires real provider keys in .env (LARGE_PROVIDER/SMALL_PROVIDER != mock).
"""

from __future__ import annotations

import argparse
import sys
import time

from callbot.config import load_settings
from callbot.container import build_system
from callbot.models import Turn

# A scripted visit that fills every required slot across multiple turns.
SCRIPT: list[str] = [
    "Hey, I just finished my visit with the doctor.",
    "I left 10 samples of Neuroline this time.",
    "We mostly talked about Neuroline, and touched on Cardiox as well.",
    "She's still a bit worried about the side effect profile though.",
    "I promised I'd send her the latest safety data by next week.",
    "Overall she seemed pretty positive about where things are heading.",
]


def _ms(t0: float) -> float:
    return (time.perf_counter() - t0) * 1000.0


def _slm_phrase_stream(small_llm, compliance, summaries, recent, utterance, question):
    """STREAM one natural bot turn from the SLM; return (text, ttft_ms, total_ms)."""
    system = (
        "You are a voice assistant helping a pharmaceutical sales rep log a visit. "
        "In ONE short, natural spoken sentence: briefly acknowledge what the rep just "
        "said, then ask the next question. Be descriptive and reflective only — never "
        "give medical advice or make any product/efficacy claims."
    )
    user = (
        f"What we know about this HCP:\n- " + "\n- ".join(summaries[:5]) + "\n\n"
        f"Recent conversation:\n{recent}\n\n"
        f"The rep just said: \"{utterance}\"\n"
        f"The next thing to find out: {question}\n\n"
        "Your one-sentence reply:"
    )
    t0 = time.perf_counter()
    ttft: float | None = None
    parts: list[str] = []
    for chunk in small_llm.stream(system, [{"role": "user", "content": user}]):
        if ttft is None:
            ttft = _ms(t0)
        parts.append(chunk)
    total = _ms(t0)
    text = compliance.guard_output("".join(parts).strip())
    return text, (ttft if ttft is not None else total), total


def run(hcp_id: str | None = None) -> dict:
    s = build_system(load_settings())
    st = s.settings
    if st.large_provider == "mock" or st.small_provider == "mock":
        print(
            "WARNING: a provider is 'mock'. Set LARGE_PROVIDER/SMALL_PROVIDER + keys "
            "in .env for a real test.\n",
            file=sys.stderr,
        )

    rep_id = "rep1"
    store, retriever, _ = s.warmer.get(rep_id)

    # Pick the HCP with the richest history so the LARGE model truly generates
    # a grounded agenda (cold-start HCPs fall back to templates, no LLM).
    if hcp_id is None:
        best, best_score = None, -1
        for h in store.hcps_for_rep(rep_id):
            ctx = store.get_hcp_context(h.id)
            score = len(ctx.interactions) + len(ctx.open_commitments) + len(ctx.open_objections)
            if score > best_score:
                best, best_score = h.id, score
        hcp_id = best

    print("=" * 70)
    print("  CallBot — LIVE multi-turn test (LLM + SLM)")
    print("=" * 70)
    print(f"  LARGE (LLM): {st.large_provider}/{st.large_model_id}")
    print(f"  SMALL (SLM): {st.small_provider}/{st.small_model_id}")
    print(f"  HCP        : {hcp_id}")
    print("-" * 70)

    ctx = retriever.retrieve(hcp_id)
    print("  HCP history (input to the LLM):")
    for line in ctx.summaries[:6]:
        print(f"    • {line}")
    print("-" * 70)

    # ---- LARGE LLM: generate the history-grounded agenda (slow path) ----
    t0 = time.perf_counter()
    agenda = s.agenda_generator.generate(ctx.hcp_context)
    agenda_ms = _ms(t0)
    store.set_cached_agenda(hcp_id, agenda)
    print(f"  [LLM] generated agenda in {agenda_ms:,.0f} ms — {len(agenda)} questions:")
    for a in agenda:
        tag = "template" if a.cold_start else "LLM"
        print(f"    ({tag}, p={a.priority:.2f}) {a.phrased_question}")
        if a.source_facts:
            print(f"        ↳ grounded in: {a.source_facts}")
    print("-" * 70)

    # ---- multi-turn conversation: SMALL SLM phrases each bot turn ----
    session = s.session_manager.start_call(rep_id, hcp_id)
    slm_latencies: list[float] = []
    slm_ttft: list[float] = []
    print("  Conversation (each BOT line is STREAMED live by the SLM):\n")
    for utterance in SCRIPT:
        session.transcript.append(Turn(speaker="rep", text=utterance))
        action = s.dialogue_manager.process_turn(session, utterance)

        question = (
            action.agenda_item.phrased_question
            if action.agenda_item
            else "wrap up and confirm everything is captured"
        )
        recent = "\n".join(f"{t.speaker}: {t.text}" for t in session.transcript[-6:])
        reply, ttft, total = _slm_phrase_stream(
            s.small_llm, s.compliance, ctx.summaries, recent, utterance, question
        )
        slm_ttft.append(ttft)
        slm_latencies.append(total)
        session.transcript.append(Turn(speaker="bot", text=reply))
        print(f"  REP> {utterance}")
        print(f"  BOT> {reply}   [SLM first-token {ttft:,.0f} ms | full {total:,.0f} ms]\n")
        if action.kind == "WRAP_UP":
            break

    # ---- LARGE LLM: writeback extraction (slow path) ----
    t0 = time.perf_counter()
    interaction = s.session_manager.end_call(session)
    writeback_ms = _ms(t0)

    print("-" * 70)
    print(f"  [LLM] writeback extraction in {writeback_ms:,.0f} ms:")
    print(f"    products_discussed : {interaction.products_discussed}")
    print(f"    samples            : {[(x.product_id, x.qty) for x in interaction.samples]}")
    print(f"    objections         : {interaction.objections}")
    print(f"    commitments        : {interaction.commitments}")
    print(f"    adverse_event_flag : {interaction.adverse_event_flag}")
    print(f"    sentiment          : {interaction.sentiment}")
    print(f"    key_points         : {interaction.key_points[:120]}")
    print("-" * 70)

    def _avg(xs: list[float]) -> float:
        return round(sum(xs) / len(xs), 1) if xs else 0.0

    summary = {
        "hcp": hcp_id,
        "models": {"large": f"{st.large_provider}/{st.large_model_id}",
                   "small": f"{st.small_provider}/{st.small_model_id}"},
        "llm_agenda_ms": round(agenda_ms, 1),
        "slm_turns": len(slm_latencies),
        "slm_ttft_ms_mean": _avg(slm_ttft),
        "slm_ttft_ms_min": round(min(slm_ttft), 1) if slm_ttft else 0.0,
        "slm_full_ms_mean": _avg(slm_latencies),
        "llm_writeback_ms": round(writeback_ms, 1),
    }
    print("  SUMMARY (latency by model role):")
    print(f"    LLM  agenda generation : {summary['llm_agenda_ms']:>10,.0f} ms")
    print(f"    SLM  first-token (TTFT): mean {summary['slm_ttft_ms_mean']:>6,.0f} ms"
          f" | best {summary['slm_ttft_ms_min']:,.0f} ms   (streaming, x{summary['slm_turns']} turns)")
    print(f"    SLM  full response     : mean {summary['slm_full_ms_mean']:>6,.0f} ms")
    print(f"    LLM  writeback extract : {summary['llm_writeback_ms']:>10,.0f} ms")
    print("=" * 70)
    return summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hcp", default=None, help="HCP id (default: richest-history HCP)")
    args = ap.parse_args()
    run(args.hcp)


if __name__ == "__main__":
    main()
