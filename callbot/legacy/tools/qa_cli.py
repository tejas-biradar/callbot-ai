"""Interactive Q&A CLI — streams the bot's answer token-by-token and prints the
response time (time-to-first-token + total) for every turn.

    python -m callbot.legacy.tools.qa_cli                     # seeded HCP (richest history)
    python -m callbot.legacy.tools.qa_cli --hcp hcp_chen
    python -m callbot.legacy.tools.qa_cli --jnj               # a barrier-rich J&J account

Type your line as the rep; the assistant streams its reply. Type 'quit' to end
(runs writeback and prints the auto-extracted log).
"""

from __future__ import annotations

import argparse
import sys
import time

from callbot.config import load_settings
from callbot.container import build_system
from callbot.models import CallSession, SlotSchema, SlotState, Turn


def _ms(t0: float) -> float:
    return (time.perf_counter() - t0) * 1000.0


def _richest_hcp(store, rep_id: str) -> str:
    best, score = None, -1
    for h in store.hcps_for_rep(rep_id):
        c = store.get_hcp_context(h.id)
        sc = len(c.interactions) + len(c.open_commitments) + len(c.open_objections)
        if sc > score:
            best, score = h.id, sc
    return best


_FOLLOWUP_HINTS = {
    "billing": "ask one specific billing follow-up — e.g. whether it's a units / NDC-to-J-code "
               "crosswalk problem or a coverage denial — and offer to flag reimbursement / market-access",
    "prior_auth": "ask whether it's step-therapy or missing documentation, and offer to flag market-access",
    "formulary": "ask what evidence the committee still needs, and offer to flag the P&T liaison",
    "copay": "ask whether a copay / patient-assistance program would help, and offer to connect patient-access",
    "clinical": "ask a brief clarifying question and offer to route it to the MSL (do NOT give medical advice)",
}


def _bot_prompt(kind: str, utt: str, question: str = "", avoid: list[str] | None = None,
                opening: bool = False, followup: bool = False, category: str = "",
                recall: bool = False, recall_text: str = "", final: bool = False,
                intro: bool = False, clarify: bool = False, topic: str = "",
                topics_open: list | None = None, discussed: str = "", fixed_topic: bool = False,
                context_fact: str = "", confirmed: str = "",
                rep_name: str = "") -> tuple[str, str]:
    safety = (
        "You are a friendly, concise voice assistant whose ONLY job is helping a pharma "
        "sales rep log a visit (products, samples, the HCP, access/coverage/barriers, "
        "objections, next steps). Sound like a real person, not a form. Never give "
        "medical advice or make product/efficacy claims; don't praise or evaluate "
        "('good idea'). You do not help with anything outside logging this visit. "
    )
    avoid_note = ""
    if avoid:
        avoid_note = " Don't reuse wording from these recent replies: " + "; ".join(avoid) + "."
    if kind == "WRAP_UP":
        if final and category == "postpone":
            return (
                safety + "The rep said they can't do the debrief right now. In ONE short, warm "
                "sentence say that's no problem and you'll be here whenever they're ready. "
                "Ask nothing, log nothing, and do NOT say anything was saved.",
                f'Rep just said: "{utt}"\nYour reply:',
            )
        if final:
            return (
                safety + "The visit is already fully logged and the rep has nothing more to "
                "add — they're just confirming/closing. In ONE short, warm sentence, sign "
                "off: confirm everything's saved and wish them well. Do NOT ask 'anything "
                "else?' or ANY question, and do NOT restate what they said. Vary the wording."
                + avoid_note,
                "Your sign-off:",
            )
        return (
            safety + "The visit seems fully logged. In ONE short sentence of under 15 words, "
            "say you've got it and ask if that covers the visit. Do NOT list or name what was "
            "captured (no 'samples, barriers and next steps' — that claims things that may not "
            "have been logged), and do NOT restate what the rep said.",
            "Your closing line:",
        )
    if kind == "RECAP":
        back = (f" Then, in a few words, return to where the debrief was by asking about: "
                f"{topic}." if topic else "")
        return (
            safety + "The rep is asking you to RECALL something from THIS call — either a "
            "general summary, OR a SPECIFIC question (e.g. 'when is the procedure planned?'). "
            "Answer ONLY from the information below. If it's a specific question, answer it "
            "DIRECTLY and briefly with what they told you (e.g. \"You mentioned it's planned "
            "for next week.\"). If it's a general recap, summarize in one or two sentences. If "
            "the answer genuinely isn't in the information below, say you don't have that noted "
            "— do NOT guess, and do NOT turn the question back on them." + back,
            f'Rep asked: "{utt}"\nWhat was logged this call: {question}\nYour answer:',
        )
    if kind == "DECLINE":
        # Measured live: without a destination the model "steered back" by restarting the
        # debrief with a menu ("what did you cover — products, samples, access...?").
        where = (f"then in the SAME sentence ask about: {topic}" if topic else
                 "then say you're ready for the next thing from the visit")
        return (
            safety + "The rep said something OUTSIDE logging the visit. In ONE short, "
            f"friendly sentence: briefly note that's outside what you can help with, {where}. "
            "Do NOT restart the debrief, do NOT ask who they saw or what they covered, and do "
            "NOT list categories. Vary the wording." + avoid_note,
            f'Rep just said: "{utt}"\nYour reply:',
        )
    if kind == "ACKNOWLEDGE":
        extra = ""
        if "sample" in utt.lower():
            extra = (" The rep mentioned leaving SAMPLES — explicitly confirm the samples "
                     "in your acknowledgement (include the count and product if they said "
                     "them; 'a few'/'some' is fine if no number was given). Don't deflect "
                     "with a generic 'thanks for the update'.")
        return (
            safety + "Reply with a SHORT, natural acknowledgement (vary it, no parroting). "
            "Acknowledge only what they said — do NOT ask for details they did not mention "
            "(who it was for, dose, dates). "
            "You MAY end with a brief, natural check-in like 'Anything else to log?'."
            + extra + avoid_note,
            f'Rep just said: "{utt}"\nYour brief acknowledgement:',
        )
    if kind == "ACK_CONCERN" and recall:
        return (
            safety + "The rep is bringing up something you ALREADY discussed and logged "
            f'earlier this call: "{recall_text}". Show that you REMEMBER it — acknowledge it\'s '
            "already flagged/noted — and either capture a NEW detail if they just added one, "
            "or confirm you'll keep it logged. Do NOT re-ask the same question or re-explain "
            "it from scratch. One short, natural sentence." + avoid_note,
            f'Rep just said: "{utt}"\nYour reply:',
        )
    if kind == "ACK_CONCERN":
        # Measured (legacy/tools/phrase_eval --suite free): the previous version told the model to
        # "engage the SPECIFICS" with a menu per barrier type, and every concern turn came back
        # inventing detail the rep never said ("endpoints and study type", "drug names, dose,
        # duration", "contract pricing") — 0/12 clean. Reflect the rep's words; add nothing.
        return (
            safety + "The rep raised a concern, objection, or access barrier. In ONE short "
            "sentence of under 20 words: name the barrier using the rep's OWN words, then do "
            "ONE of these — ask a single brief open question about it, OR offer to route it "
            "(MSL, market access, reimbursement). Use ONLY what the rep said: do NOT add "
            "examples, document types, criteria, endpoints, dates, doses, clinical or "
            "reimbursement details, or lists of possibilities; never write 'e.g.' or use "
            "parentheses. VARY the approach across turns and do NOT offer to route it every "
            "time. No medical information. Good shapes: 'Payer still sitting on the prior "
            "auth — want market access looped in?' / 'So his partner still favours "
            "cystectomy — is that his main hesitation too?'" + avoid_note,
            f'Rep just said: "{utt}"\nYour reply:',
        )
    if kind == "AE_ACK":
        return (
            safety + "The rep reported a possible side effect / adverse event. Briefly and "
            "naturally: name the SPECIFIC symptom and make clear it's going to the safety "
            "team. No medical assessment. VARY the SHAPE every time — do NOT always open "
            "with 'Thanks for…' and do NOT always end with 'anything else to add?' (that "
            "closing check-in is optional). Keep it to one short sentence. "
            "e.g. 'Got the rash logged and sent to safety.' / 'I'll flag those headaches "
            "with the safety team right away.' / 'Noted the swelling — safety team will "
            "take a look.'"
            + (f" After that acknowledgement, briefly ask about: {topic}." if topic else "")
            + avoid_note,
            f'Rep just said: "{utt}"\nYour reply:',
        )
    if kind == "SURFACE" and followup:
        hint = _FOLLOWUP_HINTS.get(
            category, "ask one specific follow-up about it and offer to flag the right team "
            "(market-access / reimbursement)")
        return (
            safety + "The rep just told you about a NEW issue, which you captured: "
            f'"{question}". In ONE short, natural sentence, follow up on THAT specific issue — '
            f"briefly show you registered it, then {hint}. Don't re-ask what they already said, "
            "and don't invent specifics or give clinical advice." + avoid_note,
            f'Rep just said: "{utt}"\nYour follow-up:',
        )
    if kind == "SURFACE":
        return (
            safety + "FIRST, in a few words, genuinely acknowledge the SPECIFIC thing the "
            "rep just said (don't repeat it verbatim, don't pivot away from it). THEN "
            "bridge to this account note, naming the SPECIFIC barrier/detail it describes "
            "(e.g. the 340B cost issue, the P&T committee review, the competitor IL-23 "
            "pathway) — not a vague 'any updates?' — and ask if there's been progress, in "
            "one short question. If the rep's last line ALREADY covers this note, engage "
            "it rather than re-asking. One or two short sentences; invent no details "
            "beyond the note.",
            f'Rep just said: "{utt}"\nAccount note: {question}\nYour reply:',
        )
    if kind == "ASK":
        if opening:
            who = f" the rep by their first name ({rep_name.split()[0]})" if rep_name.strip() else ""
            return (
                safety + "This is the START of a POST-visit logging call — the rep just "
                "FINISHED an HCP visit and wants to log it. In ONE short, friendly sentence: "
                f"greet{who} and ask if they're ready to capture the call notes. Do NOT yet "
                "ask who they saw or name any products/accounts/committees — this is just the "
                "warm-up. At most one question.",
                f'Your opening line:',
            )
        if clarify:
            # Measured live: "ask what they'd like to capture" produced a category menu and
            # abandoned the question on the table. Re-ask THAT question more plainly instead.
            if topic:
                return (
                    safety + "Your last question confused the rep. In ONE short, friendly "
                    f"sentence, apologise briefly and ask again, more plainly, about: {topic}. "
                    "Use simpler words than before. Do NOT list options or categories, give "
                    "no examples, and put nothing in parentheses - a list like '(side effects, "
                    "cost...)' puts words in the rep's mouth.",
                    f'Rep just said: "{utt}"\nYour reply:',
                )
            return (
                safety + "Your last line confused the rep. In ONE short, friendly sentence, "
                "back up and say you're just logging this visit and they can tell you "
                "whatever's next. Do NOT list options or categories, give no examples, and "
                "put nothing in parentheses - '(products, samples, access...)' is a menu, "
                "and a menu restarts the debrief.",
                f'Rep just said: "{utt}"\nYour reply:',
            )
        if topic and fixed_topic:
            # Query-graph node: the core already chose. Ask THIS, nothing else - the rep's
            # answer is recorded against this node and may advance the HCP's stage.
            others = [t for t in (topics_open or []) if t != topic]
            covered = ("\nAlready queued for later (do NOT ask these now): "
                       + "; ".join(others[:3])) if others else ""
            # A §4a-proposed account fact rides ALONG with the question rather than taking a
            # turn of its own: lead with it, then ask. One turn, both jobs — what a colleague
            # would actually say ("prior auth is still open on this one — is access sorted?").
            lead = ("\nYou also know this about the account, and it is worth leading with in "
                    "the SAME sentence before the question — mention it naturally and "
                    f"specifically, do not just allude to it: {context_fact}"
                    if context_fact else "")
            # Answers recorded without asking: say them back in a few words so a misreading
            # is heard and can be corrected - never ask them again.
            said = ("\nThe rep ALREADY told you this, so it is recorded and you must NOT ask it: "
                    f"{confirmed}. Start by saying it back in a few words (so they can correct "
                    "you if you misheard), then ask. Two short sentences at most."
                    if confirmed else "")
            return (
                safety + "You're logging this visit. Ask about EXACTLY the one topic below in "
                "ONE short, NATURAL sentence — the way a colleague would ('Any <x>?' / 'Is <x> "
                "sorted?'). Do NOT substitute a different topic, do NOT stack two topics in one "
                "breath, and do NOT use stiff constructions like 'did the topic of X come up'. "
                "Do NOT suggest what the answer might be ('was it the prior auth?') - ask it "
                "openly and let the rep say. "
                "Briefly acknowledge the rep's last point only if it flows naturally."
                + lead + said + covered + avoid_note,
                f'Rep just said: "{utt}"\nDiscussed so far: {discussed or "(nothing yet)"}\n'
                f'Ask about: {topic}\nYour question:',
            )
        if topic:
            pool = "\n".join(f"  - {t}" for t in (topics_open or [topic]))
            return (
                safety + "You're logging this visit. Below are the OPEN debrief topics and "
                "what's been captured. Pick the NEXT genuinely-open one and ask about it in ONE "
                "short, NATURAL sentence — the way a colleague would ('Did anything come up on "
                "<x>?' / 'Any <x> to note?'). Be brief and conversational. Do NOT use stiff "
                "constructions like 'did the topic of X come up' or '…that we should log', and "
                "do NOT stack two topics in one breath. Use COMMON SENSE: skip a topic already "
                "fully covered, but the same topic can recur for a DIFFERENT patient (then ask "
                "it). If everything's covered, just ask if there's anything else. Briefly "
                "acknowledge the rep's last point only if it flows naturally." + avoid_note,
                f'Rep just said: "{utt}"\nDiscussed so far: {discussed or "(nothing yet)"}\n'
                f'Open topics:\n{pool}\nYour next question:',
            )
        if intro and category == "confirm":
            return (
                safety + "You've identified the HCP, and the account graph maps this visit to "
                f"the product '{question}'. In ONE short, natural sentence, CONFIRM with the "
                "rep that this visit was about that product (e.g. 'Looks like this was about "
                "INLEXZO — that right?'). Just confirm; ask nothing else.",
                f'Rep just said: "{utt}"\nYour reply:',
            )
        if intro and category == "confirm_hcp":
            return (
                safety + "The rep answered the 'who did you see' question without naming the "
                f"HCP this call is logging for: {question or 'the HCP'}. In ONE short, natural "
                "sentence, check that this visit was with them (e.g. 'Just to confirm - that "
                "was Dr. Fulton?'). Ask only that; name no product.",
                f'Rep just said: "{utt}"\nYour reply:',
            )
        if intro and category == "product":
            return (
                safety + "You know who they met with. In ONE short, natural sentence, ask "
                "which product (brand) they focused on during the visit. Ask only this.",
                f'Rep just said: "{utt}"\nYour question:',
            )
        if intro:
            return (
                safety + "FIRST thing after the greeting: confirm WHO they saw. In ONE short, "
                "natural sentence, ask who they met with and the account name and location. Ask "
                "ONLY this — do NOT mention any product/brand/drug, samples, barriers, or 'what "
                "details'; do NOT name INLEXZO or any product. Exactly one question.",
                "Your question:",
            )
        return (
            safety + "In ONE short, natural sentence: briefly acknowledge what the rep said "
            "(naturally, not word-for-word), then ask the next question. At most one question.",
            f'Rep just said: "{utt}"\nNext question: {question}\nYour reply:',
        )

    # ---- DEFAULT / catch-all (continuity guarantee) --------------------------
    # ANY action kind not explicitly handled above still gets a natural, on-character reply:
    # acknowledge what the rep said and keep the visit-logging conversation moving. This is
    # the safety net so a new/unseen situation never reads as a gap or a bug to the rep — the
    # set of `kind`s is a small CLOSED vocabulary of response strategies, and this default
    # absorbs anything outside it.
    return (
        safety + "In ONE short, natural sentence, acknowledge what the rep just said and "
        "keep the visit-logging conversation moving (invite the next detail naturally). "
        "Don't restate it verbatim and don't go off-topic." + avoid_note,
        f'Rep just said: "{utt}"\nYour reply:',
    )


def _stream(small_llm, compliance, system: str, user: str) -> tuple[str, float, float]:
    """Stream chunks to stdout live; return (guarded_text, ttft_ms, total_ms)."""
    t0 = time.perf_counter()
    ttft = None
    parts: list[str] = []
    for chunk in small_llm.stream(system, [{"role": "user", "content": user}]):
        if ttft is None:
            ttft = _ms(t0)
        sys.stdout.write(chunk)
        sys.stdout.flush()
        parts.append(chunk)
    total = _ms(t0)
    sys.stdout.write("\n")
    return compliance.guard_output("".join(parts).strip()), (ttft if ttft is not None else total), total


def _safe_propose(reasoner, snapshot, ctx):
    try:
        return reasoner.propose(snapshot, ctx)
    except Exception:
        return None


def _load_source(s, args):
    """Return (store, retriever, rep_id, hcp_id)."""
    if args.jnj:
        from callbot.data.jnj import build_jnj_dataset, working_set_for
        from callbot.legacy.graph_retriever import DeterministicTraversalRetriever
        from callbot.store import NetworkxGraphStore

        ds = build_jnj_dataset()
        baccts = {a.id for a in ds.accounts if a.barriers}
        for r in ds.reps:
            if r.role == "OS":
                for aid in r.account_ids:
                    if aid in baccts:
                        h = next((x for x in ds.hcps
                                  if aid in x.account_ids and x.id in r.hcp_ids), None)
                        if h:
                            store = NetworkxGraphStore()
                            store.hydrate(working_set_for(ds, r.id))
                            return store, DeterministicTraversalRetriever(store), r.id, h.id
        raise SystemExit("no barrier-rich J&J account found")

    store, retr, _ = s.warmer.get(args.rep)
    hcp_id = args.hcp or _richest_hcp(store, args.rep)
    return store, retr, args.rep, hcp_id


def main() -> None:
    # Robust UTF-8 I/O regardless of console codepage (Windows cp1252 safe).
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    ap = argparse.ArgumentParser()
    ap.add_argument("--rep", default="rep1")
    ap.add_argument("--hcp", default=None)
    ap.add_argument("--jnj", action="store_true", help="use a barrier-rich J&J account")
    args = ap.parse_args()

    s = build_system(load_settings())
    st = s.settings
    store, retr, rep_id, hcp_id = _load_source(s, args)

    ctx = retr.retrieve(hcp_id).hcp_context
    agenda = store.get_cached_agenda(hcp_id)
    if not agenda:
        sys.stdout.write("(preparing agenda…)\n")
        sys.stdout.flush()
        agenda = s.agenda_generator.generate(ctx)
        store.set_cached_agenda(hcp_id, agenda)

    session = CallSession(
        id="cli", hcp_id=hcp_id, rep_id=rep_id,
        slot_state=SlotState.fresh(), agenda=agenda,
    )

    print("=" * 70)
    print(f"  CallBot Q&A   HCP={hcp_id}   SLM={st.small_provider}/{st.small_model_id}")
    if ctx.account_barriers:
        print("  Recorded account barriers:")
        for b in ctx.account_barriers:
            print(f"    ⛔ {b}")
    print("  Agenda (top questions):")
    for a in agenda[:3]:
        print(f"    • {a.phrased_question}")
    # §4a in-call background reasoning (propose/dispose), if enabled in .env
    reasoner = None
    executor = None
    pending: dict[str, object] = {}
    if st.incall_reasoning_enabled:
        from concurrent.futures import ThreadPoolExecutor

        from callbot.legacy.incall_reasoner import LLMInCallReasoner
        from callbot.llm.factory import build_llm_from_settings

        reasoner = LLMInCallReasoner(build_llm_from_settings(st, "incall"))
        executor = ThreadPoolExecutor(max_workers=1)
        print(f"  §4a in-call reasoning ON ({st.incall_provider or st.large_provider}/"
              f"{st.incall_model_id or st.large_model_id}, background)")

    print("  Type your update as the rep. 'quit' to finish.")
    print("=" * 70)

    ttfts: list[float] = []
    recent_bot: list[str] = []  # all recent bot replies (broad anti-repeat)

    # Bot initiates the call (greets first), like the live API. GREETING -> IDENTIFY.
    _ga = s.dialogue_manager.open_call(session)
    _gsys, _guser = _bot_prompt(_ga.kind, "", "", opening=True,
                                rep_name=getattr(store, "rep_name", lambda: "")())
    sys.stdout.write("BOT  ")
    sys.stdout.flush()
    _gtext, _, _ = _stream(s.small_llm, s.compliance, _gsys, _guser)
    session.transcript.append(Turn(speaker="bot", text=_gtext))
    recent_bot.append(_gtext)
    while True:
        try:
            utt = input("\nREP  ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not sys.stdin.isatty():
            print(utt)  # echo piped input so the transcript is readable
        if utt.lower() in ("quit", "exit", ""):
            break

        # §4a consume: attach the proposal computed in the gap since last turn.
        if reasoner is not None:
            fut = pending.pop(session.id, None)
            if fut is not None and fut.done():
                session.proposal = fut.result()
        had_proposal = session.proposal is not None

        session.transcript.append(Turn(speaker="rep", text=utt))
        action = s.dialogue_manager.process_turn(session, utt)
        if action.kind in ("SURFACE", "RECAP") or (action.kind == "ASK" and action.category == "confirm"):
            question = action.text or ""
        elif action.agenda_item:
            question = action.agenda_item.phrased_question
        else:
            question = "confirm everything is captured"
        avoid = (recent_bot[-3:] if action.kind in ("ACKNOWLEDGE", "ACK_CONCERN", "DECLINE", "AE_ACK")
                 or (action.kind == "WRAP_UP" and action.final) else None)
        opening = not any(t.speaker == "bot" for t in session.transcript)
        system, user = _bot_prompt(action.kind, utt, question, avoid=avoid, opening=opening,
                                   followup=action.followup, category=action.category,
                                   recall=action.recall, recall_text=action.recall_text,
                                   final=action.final, intro=action.intro, clarify=action.clarify,
                                   topic=action.topic, topics_open=action.topics_open,
                                   discussed=action.discussed,
                                   fixed_topic=bool(getattr(action, "node_id", "")),
                                   context_fact=getattr(action, "context_fact", ""),
                                   confirmed=getattr(action, "confirmed", ""))

        sys.stdout.write("BOT  ")
        sys.stdout.flush()
        text, ttft, total = _stream(s.small_llm, s.compliance, system, user)
        ttfts.append(ttft)
        tag = f"{action.kind}{' via §4a' if had_proposal else ''}"
        print(f"     ⏱  {ttft:,.0f} ms to first token  |  {total:,.0f} ms total   [{tag}]")
        session.transcript.append(Turn(speaker="bot", text=text))
        recent_bot.append(text)

        # §4a propose: kick off background reasoning for the NEXT turn (runs while
        # the rep types/speaks; consumed at the start of the next turn).
        if reasoner is not None and executor is not None:
            ctx_now = store.get_hcp_context(hcp_id)
            pending[session.id] = executor.submit(
                _safe_propose, reasoner, session.model_copy(deep=True), ctx_now
            )

    # ---- writeback ----
    if len(session.transcript) >= 2:
        print("\n" + "=" * 70)
        print("  WRITEBACK (auto-extracted):")
        transcript = "\n".join(f"{t.speaker.upper()}: {t.text}" for t in session.transcript)
        t0 = time.perf_counter()
        inter = s.extractor.extract(transcript, hcp_id, rep_id, SlotSchema.default())
        inter.adverse_event_flag = (
            inter.adverse_event_flag or s.compliance.detect_adverse_event(transcript)
        )
        wb = _ms(t0)
        print(f"    products    : {inter.products_discussed}")
        print(f"    samples     : {[(x.product_id, x.qty) for x in inter.samples]}")
        print(f"    objections  : {inter.objections}")
        print(f"    commitments : {inter.commitments}")
        print(f"    AE flag     : {inter.adverse_event_flag}   sentiment: {inter.sentiment}")
        print(f"    [extraction {wb:,.0f} ms on {st.extractor_model_id or st.large_model_id}]")
        if ttfts:
            print(f"    avg first-token across {len(ttfts)} turns: "
                  f"{sum(ttfts)/len(ttfts):,.0f} ms")
        print("=" * 70)


if __name__ == "__main__":
    main()
