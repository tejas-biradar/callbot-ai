# doctor_level  (PASS)

    BOT: Hi Carlos, how was your day? Ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Understood. Who did you meet with, and what was the account name and location?    [id_who | 5117 ms]
    REP: Dr. Grace Whitaker at Riverbend Surgery Center in Columbus
    BOT: Okay. Let me check the physician record for that physician. I found Dr. Grace Whitaker affiliated with Riverbend Surgery Center in Columbus, OH. Is that the same HCP and account you visited?    [id_confirm_match | 1332 ms]
    REP: Yes.
    BOT: Got it. What came up around treatment paradigm, practical barriers, and current or upcoming INLEXZO patient opportunities for this HCP?    [opener_broad | 3758 ms]
    REP: Saw Dr. Whitaker, one patient on INLEXZO, doing well.
    BOT: Is that current patient continuing INLEXZO as planned, or is anything still on hold?    [current_patient_status | 33581 ms]
    REP: Yeah, she's continuing as planned, nothing on hold.
    BOT: Besides the current INLEXZO patient, did Doctor Whitaker mention any other possible patients, and are they still on BCG or post BCG failure?    [other_patients | 18335 ms]
    REP: Not really, no other candidates right now.
    BOT: Thanks. Any barriers right now that are preventing Doctor Whitaker from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 6972 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Do they have any INLEXZO insertion procedure scheduled right now?    [insertion_scheduled | 37020 ms]
    REP: Next dose is on the calendar for the 14th.
    BOT: Got it. Where will that take place, and is any day-of or prep support needed?    [site_and_support | 9813 ms]
    REP: In the office, and they're good, no support needed.
    BOT: Okay, thanks. Any challenges that could affect that upcoming dose, like symptoms, access, shipment, or training?    [challenge_sweep | 19621 ms]
    REP: Nope, nothing else.
    BOT: Okay, thanks. What did Doctor Whitaker say about which patients are appropriate for INLEXZO?    [profile_criteria | 45793 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: Thanks. Does Doctor Whitaker usually try anything before INLEXZO once the post-BCG status is clear?    [profile_post_bcg | 8450 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: Earlier you logged the nursing team still needing insertion and removal training. Any update on that from Doctor Whitaker?    [account_barrier_1 | 27222 ms]
    REP: The in-service is booked for next Thursday, so nearly there.
    BOT: Noted - still open. To recap: Dr. Grace Whitaker at Riverbend Surgery Center. 1 started. Scheduled: Next dose is on the calendar for the 14th. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: Yeah, she's continuing as planned, nothing on hold. Possible new patients: Not really, no other candidates right now. Are we ready to wrap up this note?    [close | 5258 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 3122 ms]

written: [{"id": "bar_02c", "account_id": "acct_us_uro_02", "say": "the nursing team still needing insertion and removal training", "outcome": "still_open", "words": "The in-service is booked for next Thursday, so nearly there.", "taken": false}]
problems: []
record: {"asked": ["greet_ready", "id_who", "id_lookup", "id_confirm_match", "opener_broad", "current_patient_status", "other_patients", "no_candidate_barrier", "insertion_scheduled", "site_and_support", "challenge_sweep", "profile_criteria", "profile_post_bcg", "account_barrier_1", "close"], "taken": [], "wants_to_stop": false, "cases": [{"who": "patient on INLEXZO doing well", "phase": "M", "count": 1}], "flags": [], "outcomes": {"greet_ready": "yes", "id_confirm_match": "yes", "other_patients": "none", "insertion_scheduled": "scheduled", "account_barrier_1": "still_open", "close": "yes"}, "account_barriers": [{"slot": 1, "id": "bar_02c", "account_id": "acct_us_uro_02", "say": "the nursing team still needing insertion and removal training", "mine": true, "about_doctor": true, "when": "in September", "label": "the training item", "documented": "Dr. Whitaker's nursing team has not completed insertion and removal training; wants an in-service before the first case.", "as_of": "2026-09-02", "source": "rep call note"}], "confirmed": true}