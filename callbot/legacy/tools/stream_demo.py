"""Streamed Q&A view — shows the question/answer and time-to-first-token (TTFT)
for EVERY model event in a real call: agenda (LLM), each turn (SLM), writeback
extraction (extractor model). Reads providers from .env.

    python -m callbot.legacy.tools.stream_demo            # richest-history HCP
    python -m callbot.legacy.tools.stream_demo --hcp hcp_chen
"""

from __future__ import annotations

import argparse
import json
import time

from callbot.legacy.agenda_generator import _SYSTEM_PROMPT as AGENDA_SYS
from callbot.legacy.agenda_generator import _serialize_context
from callbot.config import load_settings
from callbot.container import build_system
from callbot.legacy.extractor import _SYSTEM_PROMPT as EXTRACT_SYS
from callbot.models import SlotSchema, Turn

SCRIPT = [
    "Hi, I just wrapped up my visit with the doctor.",
    "I left 10 samples of Neuroline this time.",
    "We mostly talked about Neuroline and touched on Cardiox.",
    "She's still worried about the side effect profile.",
    "I'll send the comparison data next week.",
]


def _ms(t0: float) -> float:
    return (time.perf_counter() - t0) * 1000.0


def _stream(llm, system: str, user: str) -> tuple[str, float, float]:
    """Stream a call; return (full_text, ttft_ms, total_ms)."""
    t0 = time.perf_counter()
    ttft = None
    parts: list[str] = []
    for chunk in llm.stream(system, [{"role": "user", "content": user}]):
        if ttft is None:
            ttft = _ms(t0)
        parts.append(chunk)
    total = _ms(t0)
    return "".join(parts), (ttft if ttft is not None else total), total


def _extract_json(text: str) -> str | None:
    """Pull the first balanced JSON object/array out of streamed text."""
    start = next((i for i, c in enumerate(text) if c in "[{"), -1)
    if start < 0:
        return None
    depth, instr, esc = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if esc:
            esc = False
            continue
        if c == "\\":
            esc = True
            continue
        if c == '"':
            instr = not instr
            continue
        if instr:
            continue
        if c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return text[start:]


def _bar(label: str, ttft: float, total: float) -> str:
    return f"  ⏱  first-token {ttft:>7,.0f} ms   |   full {total:>7,.0f} ms   [{label}]"


def run(hcp_id: str | None = None) -> None:
    s = build_system(load_settings())
    st = s.settings
    store, retriever, _ = s.warmer.get("rep1")

    if hcp_id is None:
        best, score = None, -1
        for h in store.hcps_for_rep("rep1"):
            c = store.get_hcp_context(h.id)
            sc = len(c.interactions) + len(c.open_commitments) + len(c.open_objections)
            if sc > score:
                best, score = h.id, sc
        hcp_id = best

    print("=" * 74)
    print("  STREAMED Q&A + time-to-first-token, per event")
    print(f"  LLM={st.large_provider}/{st.large_model_id}  "
          f"SLM={st.small_provider}/{st.small_model_id}  "
          f"EXTRACT={st.extractor_provider or st.large_provider}/"
          f"{st.extractor_model_id or st.large_model_id}")
    print(f"  HCP={hcp_id}")
    print("=" * 74)

    # ---------- EVENT: AGENDA (LLM, streamed) ----------
    ctx = retriever.retrieve(hcp_id).hcp_context
    agenda_user = (
        "Generate a ranked agenda for the next visit with this HCP.\n\n"
        f"HCP Context:\n{_serialize_context(ctx)}\n\n"
        "Return a JSON array of AgendaItem objects with fields: id, hcp_id, "
        "target_slot, phrased_question, rationale, priority, source_facts, cold_start."
    )
    print("\n▶ EVENT: AGENDA  (LLM)")
    print("  Q: next-visit questions grounded in this HCP's history")
    text, ttft, total = _stream(s.large_llm, AGENDA_SYS, agenda_user)
    print(_bar(st.large_model_id, ttft, total))
    print("  A:")
    try:
        items = json.loads(_extract_json(text))
        items.sort(key=lambda x: x.get("priority", 0), reverse=True)
        for it in items:
            print(f"     • ({it.get('priority')}) {it.get('phrased_question')}")
    except Exception:
        print("    " + text[:300])

    # ---------- EVENTS: each TURN (SLM, streamed) ----------
    session = s.session_manager.start_call("rep1", hcp_id)
    summaries = retriever.retrieve(hcp_id).summaries
    for i, utt in enumerate(SCRIPT, 1):
        session.transcript.append(Turn(speaker="rep", text=utt))
        action = s.dialogue_manager.process_turn(session, utt)
        question = (action.agenda_item.phrased_question if action.agenda_item
                    else "wrap up and confirm everything is captured")
        recent = "\n".join(f"{t.speaker}: {t.text}" for t in session.transcript[-6:])
        sys_p = (
            "You are a voice assistant helping a pharma sales rep log a visit. In ONE "
            "short, natural spoken sentence, acknowledge what the rep said then ask the "
            "next question. Descriptive/reflective only; no medical advice or claims."
        )
        user_p = (
            "HCP facts:\n- " + "\n- ".join(summaries[:4]) + "\n\n"
            f"Recent:\n{recent}\n\nRep just said: \"{utt}\"\n"
            f"Next to find out: {question}\nYour one-sentence reply:"
        )
        text, ttft, total = _stream(s.small_llm, sys_p, user_p)
        reply = s.compliance.guard_output(text.strip())
        session.transcript.append(Turn(speaker="bot", text=reply))
        print(f"\n▶ EVENT: TURN {i}  (SLM)")
        print(f"  Q (rep): {utt}")
        print(f"  A (bot): {reply}")
        print(_bar(st.small_model_id, ttft, total))

    # ---------- EVENT: WRITEBACK EXTRACTION (extractor model, streamed) ----------
    transcript = "\n".join(f"{t.speaker.upper()}: {t.text}" for t in session.transcript)
    schema = SlotSchema.default()
    slot_desc = "\n".join(f"  {k}: {v}" for k, v in schema.slots.items())
    extract_user = (
        "Extract a structured Interaction from the following transcript.\n\n"
        f"Slot schema:\n{slot_desc}\n\nTranscript:\n{transcript}\n\n"
        "Return a JSON object with fields: id, hcp_id, rep_id, date, products_discussed, "
        "samples, key_points, objections, commitments, sentiment, adverse_event_flag, "
        "raw_transcript."
    )
    print("\n▶ EVENT: WRITEBACK EXTRACTION  (extractor)")
    print("  Q: structure the finished transcript into a log")
    text, ttft, total = _stream(s.extractor._llm, EXTRACT_SYS, extract_user)
    print(_bar(st.extractor_model_id or st.large_model_id, ttft, total))
    try:
        d = json.loads(_extract_json(text))
        print("  A:")
        print(f"     products   : {d.get('products_discussed')}")
        print(f"     samples    : {d.get('samples')}")
        print(f"     objections : {d.get('objections')}")
        print(f"     commitments: {d.get('commitments')}")
        print(f"     AE flag    : {d.get('adverse_event_flag')}   sentiment: {d.get('sentiment')}")
    except Exception:
        print("    " + text[:300])
    print("=" * 74)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hcp", default=None)
    args = ap.parse_args()
    run(args.hcp)


if __name__ == "__main__":
    main()
