"""Integration: the tree-walk debrief core behind the SAME HTTP surface (DIALOGUE_CORE=debrief).

Offline: what each reply was read as is scripted per tree node, so the test exercises the wiring -
start / turn / stream / state / end, the roster lookup, the AE route, the recap the rep confirms,
and the write-back with the stage derived from the visit record.
"""

from __future__ import annotations

import json

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import callbot.apps.api as api  # noqa: E402
from callbot.config import Settings  # noqa: E402
from callbot.core.record import Case, Filed, IdentityReading, MatchReading, PlacementReading, TurnReading  # noqa: E402


class ScriptedReadings:
    """Stands in for the Comprehender: one reading per (tree node, reply)."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, str]] = []

    def read(self, node_id, question, reply, record) -> TurnReading:
        self.seen.append((node_id, reply))
        low = reply.lower()
        if "spasms" in low:
            return TurnReading(events=["adverse_event"], move="more_info", also_says_more=True)
        if node_id == "greet_ready":
            return TurnReading(outcome="yes")
        if node_id == "id_who":
            return TurnReading(identity=IdentityReading(hcp_name="Dr. Matthew Fulton", has_first_and_last_name=True))
        if node_id == "id_confirm_match":
            return TurnReading(outcome="yes")
        if node_id == "opener_broad":
            return TurnReading(placement=PlacementReading(cases=[Case(who="started", phase="M", count=1),
                                                                 Case(who="identified", phase="B", count=3)],
                                                          identified=4, started=1),
                               filed=[Filed(node="pipeline_barriers", quote="the ASC has no buy-and-bill process yet")])
        if node_id == "close":
            return TurnReading(outcome="yes")
        return TurnReading()


@pytest.fixture()
def client(tmp_path):
    api.app.state.settings_override = Settings(
        large_provider="mock", small_provider="mock", extractor_provider="mock", classifier_provider="mock",
        incall_provider="mock", matcher_impl="lexical", incall_reasoning_enabled=False,
        rolling_extraction_enabled=False, working_set_loader="jnj", warm_on_startup=False,
        snapshot_path=str(tmp_path / "snap.json"), dialogue_core="debrief",
    )
    with TestClient(api.app) as c:
        fake = ScriptedReadings()
        api.app.state.debrief.comprehender = fake
        c.fake = fake
        yield c
    api.app.state.settings_override = None


def _walk(c, sid, first, more=()):
    """Answer until the call closes; returns every turn response."""
    out, queue = [], [first, *more]
    for _ in range(40):
        r = c.post(f"/calls/{sid}/turn", json={"utterance": queue.pop(0) if queue else "Nothing more on that."}).json()
        out.append(r)
        if r["closed"]:
            break
    return out


def test_debrief_core_answers_the_same_http_surface(client):
    st = client.post("/calls", json={"rep_id": "os_001"}).json()
    sid = st["session_id"]
    assert st["core"] == "debrief" and st["greeting"]

    turns = _walk(client, sid, "Yes, ready.", [
        "I met Dr. Fulton.", "Okay.", "Yes, that's him.",
        "He has 4 identified and 1 started. The ASC has no buy-and-bill process yet.",
        "One patient had painful bladder spasms after the last dose."])
    assert turns[-1]["closed"], "the call never closed"
    assert turns[-1]["reply"].startswith("Thanks"), "the call ended in silence"
    for r in turns:
        assert r["core"] == "debrief" and isinstance(r["reply"], str) and "wall_ms" in r
        assert "_" not in (r["debrief"]["topic"] or ""), "a node id leaked as a topic"

    # the roster: 'Dr. Fulton' is found among the rep's own HCPs and said back in full
    assert any("Matthew Fulton" in r["reply"] for r in turns)
    # the adverse event went to the safety queue on the turn it was heard, and its follow-up was asked
    ae = next(r for r in turns if r["ae_routed"])
    assert "adverse_event" in ae["debrief"]["events"] and ae["debrief"]["node"] == "ae_reported"
    # what the rep volunteered at the opener was filed on the tree, with the Flow NBQ node it informs
    opener = next(r for r in turns if r["debrief"]["filed"])
    assert opener["debrief"]["filed"][0]["node"] == "pipeline_barriers"
    assert any(n.startswith("filed unasked") for n in opener["debrief"]["notes"])
    # the rep hears a recap before the call closes
    assert any(r["kind"] == "WRAP_UP" and "recap" in r["reply"].lower() for r in turns)

    state_gone = client.get(f"/calls/{sid}")
    assert state_gone.status_code == 200 and state_gone.json()["core"] == "debrief"

    end = client.post(f"/calls/{sid}/end").json()
    assert end["written"] == {"interaction": True, "stage": True, "unmatched": False, "state": True, "barriers": False}
    # the STATE OF PLAY is left for the next call: counts, where each patient stands, the rep's words per question
    store, _retriever, _ = api.app.state.sys.warmer.get("os_001")
    on_file = store.get_visit_state("hcp_uro_fulton", api.app.state.debrief.product_id)
    assert on_file["identified"] == 4 and on_file["started"] == 1 and on_file["visits"] == 1
    assert on_file["said"].get("pipeline_barriers") and on_file["stage"]
    assert any(i["kind"] == "barrier" and i["words"] for i in on_file["open_items"])
    assert end["hcp_id"] == "hcp_uro_fulton" and end["stage"]
    assert end["interaction"]["adverse_event_flag"] is True
    assert any("buy-and-bill" in o for o in end["interaction"]["objections"])
    assert client.get(f"/calls/{sid}").status_code == 404


def test_debrief_stage_is_persisted_for_the_next_visit(client):
    sid = client.post("/calls", json={"rep_id": "os_001"}).json()["session_id"]
    _walk(client, sid, "Yes, ready.", ["I met Dr. Fulton.", "Okay.", "Yes, that's him.",
                                       "He has 4 identified and 1 started."])
    end = client.post(f"/calls/{sid}/end").json()
    store, _retriever, _ = api.app.state.sys.warmer.get("os_001")
    assert end["stage"] and store.get_product_stage("hcp_uro_fulton", end["interaction"]["products_discussed"][0]) == end["stage"]
    assert f"int_{sid}" in store._interactions and store._interactions[f"int_{sid}"].hcp_id == "hcp_uro_fulton"


def test_debrief_turn_stream_is_sse_with_the_full_turn_at_done(client):
    sid = client.post("/calls", json={"rep_id": "os_001"}).json()["session_id"]
    with client.stream("POST", f"/calls/{sid}/turn/stream", json={"utterance": "Yes, ready."}) as resp:
        assert resp.status_code == 200
        body = "".join(resp.iter_text())
    events = [b.split("\n")[0].removeprefix("event: ") for b in body.strip().split("\n\n")]
    assert events[0] == "meta" and events[-1] == "done" and "token" in events
    done = json.loads(body.strip().split("\n\n")[-1].split("data: ", 1)[1])
    spoken = "".join(json.loads(b.split("data: ", 1)[1])["text"] for b in body.strip().split("\n\n") if b.startswith("event: token"))
    assert spoken.strip() == done["reply"].strip()


def test_words_that_look_like_an_adverse_event_reach_the_safety_queue_even_when_the_reading_missed_them(client):
    """Fail-open backstop, as in the legacy core: a human triages; the conversation is not changed."""
    sid = client.post("/calls", json={"rep_id": "os_001"}).json()["session_id"]
    for line in ("Yes, ready.", "I met Dr. Fulton.", "Okay.", "Yes, that's him."):
        client.post(f"/calls/{sid}/turn", json={"utterance": line})
    # the scripted reading only flags 'spasms'; this is caught by the detector alone
    r = client.post(f"/calls/{sid}/turn", json={"utterance": "One patient was hospitalized with a severe rash after the dose."}).json()
    assert r["ae_routed"] is True and "adverse_event" not in r["debrief"]["events"]
    end = client.post(f"/calls/{sid}/end").json()
    assert end["interaction"]["adverse_event_flag"] is True


def test_a_restatement_that_would_make_a_claim_is_never_spoken():
    from callbot.compliance import RulesPlusLLMCompliance
    from callbot.core.comprehend import Comprehender
    from callbot.core.tree import DebriefTree

    class Speaker:
        def __init__(self, text): self.text = text
        def complete(self, **_): return self.text

    class Faithful:                       # the reading model, here only asked whether the restatement is faithful
        def __init__(self, verdict): self.verdict = verdict
        def complete(self, response_model=None, **_): return response_model(outcome=self.verdict)

    guard = RulesPlusLLMCompliance().guard_output
    tree = DebriefTree.load()
    claim = Comprehender(Faithful("FAITHFUL"), tree, cache_path=None, speaker=Speaker("Noted - INLEXZO is clinically proven and cures most patients."), guard=guard)
    plain = Comprehender(Faithful("FAITHFUL"), tree, cache_path=None, speaker=Speaker("Noted - the ASC has no buy-and-bill process yet."), guard=guard)
    twisted = Comprehender(Faithful("CHANGES_OR_ADDS"), tree, cache_path=None, speaker=Speaker("Noted - the visit is for the approved patient."), guard=guard)
    assert twisted.reflect("For the approved patient, he is proceeding and likely starting next Tuesday.") == ""   # unfaithful: never spoken
    assert claim.reflect("He said it is clinically proven and cures most patients.") == ""
    assert plain.reflect("The ASC has no buy-and-bill process yet.") == "Noted - the ASC has no buy-and-bill process yet."


# ---- identity: the rep's word wins (domain decision 2026-09-19) ----

class RejectsTheMatch(ScriptedReadings):
    """'no, account is Boston Medical Center' - the same doctor, another account."""

    def read(self, node_id, question, reply, record) -> TurnReading:
        if node_id == "id_confirm_match":
            return TurnReading(outcome="no", match=MatchReading(verdict="SAME_DOCTOR_OTHER_PLACE", account="boston medical center"))
        if node_id == "id_city_state":
            return TurnReading(identity=IdentityReading(location="Boston, MA"))
        if node_id == "id_confirm_as_provided":
            return TurnReading(outcome="yes")
        return super().read(node_id, question, reply, record)


class DoctorNotInTheRoster(ScriptedReadings):
    def read(self, node_id, question, reply, record) -> TurnReading:
        if node_id == "id_who":
            return TurnReading(identity=IdentityReading(hcp_name="dr shah", last_name="shah"))
        if node_id == "id_name":
            return TurnReading(identity=IdentityReading(hcp_name="shah gouse", last_name="gouse", has_first_and_last_name=True))
        if node_id == "id_spell_last":
            return TurnReading(identity=IdentityReading(last_name="Shah"))          # 's-h-a-h', read as the name it spells
        if node_id == "id_city_state":
            return TurnReading(identity=IdentityReading(account="boston medical center"))   # an account, not a city: still the answer
        if node_id == "id_confirm_as_provided":
            return TurnReading(outcome="yes")
        return super().read(node_id, question, reply, record)


def test_a_rejected_roster_match_is_captured_as_the_rep_gave_it(client):
    api.app.state.debrief.comprehender = RejectsTheMatch()
    sid = client.post("/calls", json={"rep_id": "os_001"}).json()["session_id"]
    said = []
    # the lookup line and the roster match are ONE bot turn, so the rep's next words answer the match
    for line in ("Yes, ready.", "I met Dr. Fulton.", "no account is boston medical center", "Boston, Massachusetts", "Yes."):
        said.append(client.post(f"/calls/{sid}/turn", json={"utterance": line}).json())
    assert "Uro Group" in said[1]["reply"]                                     # the roster's version was offered...
    after_no = said[2]
    assert after_no["debrief"]["node"] == "id_city_state", "the same confirmation must never be asked twice"
    assert "Uro Group" not in after_no["reply"]                                # ...and dropped the moment the rep said otherwise
    confirm = said[3]["reply"]
    assert "Boston Medical Center" in confirm and "as provided" in confirm and "Uro Group" not in confirm
    assert said[4]["debrief"]["node"] == "opener_broad"
    end = client.post(f"/calls/{sid}/end").json()
    assert end["hcp_id"] == "hcp_uro_fulton" and end["written"]["unmatched"] is False      # the same doctor: their record
    assert any("ACCOUNT AS THE REP GAVE IT" in n and "Boston Medical Center" in n and "Uro Group" in n for n in end["interaction"]["notes"])
    assert "Boston Medical Center" in end["interaction"]["key_points"] and "Uro Group" not in end["interaction"]["key_points"]


def test_a_doctor_the_roster_does_not_have_never_lands_in_another_doctors_record(client):
    api.app.state.debrief.comprehender = DoctorNotInTheRoster()
    sid = client.post("/calls", json={"rep_id": "os_001"}).json()["session_id"]
    turns = []
    for line in ("Yes.", "I have met with dr shah", "shah gouse", "s-h-a-h", "boston medical center", "yes"):
        turns.append(client.post(f"/calls/{sid}/turn", json={"utterance": line}).json())
    confirm = turns[4]["reply"]
    assert "Dr. Shah Gouse at Boston Medical Center" in confirm, confirm          # said back as written, not 'shah gouse'
    _walk(client, sid, "He has 4 identified and 1 started.")
    state = client.get(f"/calls/{sid}")
    store, _retriever, _ = api.app.state.sys.warmer.get("os_001")
    before = store.get_product_stage("hcp_uro_fulton", "brand_inlexzo")
    end = client.post(f"/calls/{sid}/end").json()
    assert end["hcp_id"] == "" and end["written"] == {"interaction": True, "stage": False, "unmatched": True, "state": False, "barriers": False}
    assert store.get_visit_state("hcp_uro_fulton", "brand_inlexzo") == {}, "another doctor's file was written"
    assert store.get_product_stage("hcp_uro_fulton", "brand_inlexzo") == before, "another doctor's stage was changed"
    assert any(n.startswith("NOT IN THE ROSTER") for n in end["interaction"]["notes"])
    assert state.status_code in (200, 404)


def _a_call(c, first="Yes, ready.", more=("I met Dr. Fulton.", "Okay.", "Yes, that's him.", "He has 4 identified and 1 started.")):
    sid = c.post("/calls", json={"rep_id": "os_001"}).json()["session_id"]
    _walk(c, sid, first, list(more))
    out = c.post(f"/calls/{sid}/end").json()
    out["call_id"] = f"int_{sid}"
    return out


def test_the_state_of_play_carries_to_the_next_call_and_two_calls_cannot_drop_each_other(client):
    """The cross-visit contract. Before this, the only thing written between calls was the stage - and `to_state` dropped
    even that on reload, so every call started blank and every answer had to be re-extracted from free narrative."""
    store, _retriever, _ = api.app.state.sys.warmer.get("os_001")
    product = api.app.state.debrief.product_id

    first = _a_call(client)
    doc = store.get_visit_state("hcp_uro_fulton", product)
    assert first["written"]["state"] and doc["visits"] == 1 and doc["version"] == 1
    assert doc["identified"] == 4 and doc["started"] == 1
    # every fact says where it came from: which call, which day, which rep
    entry = next(iter(doc["said"].values()))
    assert entry["call"] == first["call_id"] and entry["rep_id"] == "os_001" and entry["as_of"]
    assert doc["counts_rep"] == "os_001" and doc["counts_as_of"]

    # a write from somewhere else lands between the two calls; the next call must MERGE, not overwrite
    meanwhile = dict(doc)
    meanwhile["said"] = {**doc["said"], "education_topics": {"words": "they asked for an in-service", "as_of": doc["as_of"],
                                                            "rep_id": "os_002", "call": "int_other"}}
    meanwhile["version"] = 7
    store.set_visit_state("hcp_uro_fulton", product, meanwhile)

    second = _a_call(client)
    after = store.get_visit_state("hcp_uro_fulton", product)
    assert second["written"]["state"] and after["version"] == 8 and after["visits"] == 2   # written onto what was there
    assert after["said"]["education_topics"]["rep_id"] == "os_002", "the other call's work was dropped"
    assert after["said"]["opener_broad"]["call"] == second["call_id"], "this call's own answer is not on file"

    # and it all survives a save + reload, which is what a durable backend does
    reloaded = type(store)()
    reloaded.from_state(store.to_state())
    assert reloaded.get_visit_state("hcp_uro_fulton", product) == after
    assert reloaded.get_product_stage("hcp_uro_fulton", product) == store.get_product_stage("hcp_uro_fulton", product)


def test_a_patient_identifier_never_reaches_the_file(client):
    """A control event records nothing, so a name the rep blurts cannot be written to a place we read back for years."""
    store, _retriever, _ = api.app.state.sys.warmer.get("os_001")
    product = api.app.state.debrief.product_id
    _a_call(client, more=["I met Dr. Fulton.", "Okay.", "Yes, that's him.",
                          "He has 4 identified and 1 started.", "The next one is Mr. Albert Smith, 67."])
    assert "Smith" not in json.dumps(store.get_visit_state("hcp_uro_fulton", product))


def test_a_file_written_by_a_version_we_do_not_understand_is_ignored_not_guessed_at(client):
    store, _retriever, _ = api.app.state.sys.warmer.get("os_001")
    product = api.app.state.debrief.product_id
    store.set_visit_state("hcp_uro_fulton", product, {"identified": "four-ish", "said": "not a dict"})
    end = _a_call(client)                                   # the call runs normally and rewrites the file cleanly
    assert end["written"]["state"] and store.get_visit_state("hcp_uro_fulton", product)["identified"] == 4


# ---- the web page and the server-side review record: the CLI and the page are thin clients of the SAME endpoints ----

def test_the_validation_page_is_served_by_the_api(client):
    page = client.get("/ui")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    # one page, both flows: the post-call debrief (/calls) and the pre-call prep (/precalls)
    assert "Call debrief validation" in page.text and '"/calls"' in page.text and '"/precalls"' in page.text
    assert "Post-call debrief" in page.text and "Pre-call prep" in page.text
    assert client.get("/", follow_redirects=False).headers["location"] == "/ui"


def test_health_says_which_core_build_and_reading_models_answer(client):
    h = client.get("/health").json()
    assert h["core"] == "debrief" and h["build"] and "memory" in h["models"]
    # every model client a turn uses was warmed before the first call (offline here: the mock answers at once)
    assert h["warm_up"] and all(v.endswith("ms") for v in h["warm_up"].values()), h["warm_up"]
    assert h["models"]["memory"].startswith("mock:"), "an offline test must never reach a real model"


def test_targets_list_who_a_validation_call_can_be_made_as(client):
    t = client.get("/targets").json()
    assert t["core"] == "debrief"
    assert any(x["rep_id"] == "os_001" and x["hcp_id"] == "hcp_uro_fulton" and x["role"] == "OS" for x in t["targets"])


def test_the_review_record_notes_and_export_live_on_the_server(client):
    sid = client.post("/calls", json={"rep_id": "os_001", "reviewer": "QA", "client": "ui"}).json()["session_id"]
    client.post(f"/calls/{sid}/turn", json={"utterance": "Yes, ready."})
    note = client.post(f"/calls/{sid}/note", json={"text": "expected it to ask about scheduling here"}).json()
    assert note["ok"] and note["after_turn"] == 1
    assert client.post(f"/calls/{sid}/note", json={"text": "   "}).status_code == 400

    js = client.get(f"/calls/{sid}/export?fmt=json").json()
    assert js["format"] == "nbq-export/1" and js["meta"]["client"] == "ui" and js["meta"]["reviewer"] == "QA"
    assert [e["type"] for e in js["events"]] == ["greeting", "turn", "note"]
    assert js["events"][1]["notes"], "a turn carries how the bot read it"
    md = client.get(f"/calls/{sid}/export?fmt=md")
    assert md.status_code == 200 and "REVIEWER NOTE (after turn 1)" in md.text
    assert client.get(f"/calls/{sid}/export?fmt=xml").status_code == 400

    _walk(client, sid, "I met Dr. Fulton.", ["Okay.", "Yes, that's him.", "He has 4 identified and 1 started."])
    end = client.post(f"/calls/{sid}/end").json()
    after = client.get(f"/calls/{sid}/export?fmt=json")                   # the record outlives the call
    assert after.status_code == 200 and after.json()["events"][-1]["type"] == "end"
    assert after.json()["logged"]["key_points"] == end["interaction"]["key_points"]
    assert "What would be logged" in client.get(f"/calls/{sid}/export?fmt=md").text


def test_an_unknown_call_has_no_record(client):
    assert client.get("/calls/nosuchcall/export").status_code == 404
    assert client.post("/calls/nosuchcall/note", json={"text": "x"}).status_code == 404
