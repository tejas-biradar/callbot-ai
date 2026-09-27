# hold_on  (PASS)

    BOT: Hi Carlos, good to connect. Ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Okay. Who did you meet with, and what was the account name and location?    [id_who | 4175 ms]
    REP: Dr. Elena Marsh at Lakeshore
    BOT: Thanks. Let me check the HCP roster for that physician. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 1402 ms]
    REP: Yes, that's her.
    BOT: Okay, thanks. What information did you learn about this HCP's treatment approach, any barriers, and any current or future INLEXZO patient opportunities?    [opener_broad | 3891 ms]
    REP: One on INLEXZO, all fine.
    BOT: Noted - I've captured that. Is that current patient continuing INLEXZO as planned, or is anything still on hold?    [current_patient_status | 45171 ms]
    REP: Yeah, she's continuing as planned, nothing on hold.
    BOT: Besides the current INLEXZO patient, did Doctor Marsh mention any other possible patients, and are they still on BCG or post BCG failure?    [other_patients | 20426 ms]
    REP: Not really, no other candidates right now.
    BOT: Okay. Any barriers right now that are preventing Doctor Marsh from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 7594 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Understood. Do they have an INLEXZO dose or insertion already scheduled for the current patient?    [insertion_scheduled | 22955 ms]
    REP: Next dose is on the calendar for the 14th.
    BOT: Got it. Where will that take place, and is any day-of or prep support needed?    [site_and_support | 9089 ms]
    REP: In the office, and they're good, no support needed.
    BOT: Understood. Any challenges that could affect that upcoming dose, like symptoms, access, shipment, or training?    [challenge_sweep | 20839 ms]
    REP: Nope, nothing else.
    BOT: What did Doctor Marsh say about which patients are appropriate for INLEXZO?    [profile_criteria | 29087 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: Got it. How does Doctor Marsh think through options once BCG is no longer working?    [profile_post_bcg | 7781 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: Earlier you logged the Blue Cross prior authorization still pending for the first two patients. Any update on that from this visit?    [account_barrier_1 | 7067 ms]
    REP: Hang on, let me pull up my notes.
    BOT: We can pause here. Tell me when you are ready.    [pause | 3173 ms]
    REP: Okay, I'm back.
    BOT: Coming back to my question - Earlier you logged the Blue Cross prior authorization still pending for the first two patients. Any update on that from this visit?    [account_barrier_1 | 7027 ms]
    REP: Okay - still waiting on Blue Cross for both.
    BOT: Noted - still open. To recap: Dr. Elena Marsh at Lakeshore Urology Associates. 1 started. Scheduled: Next dose is on the calendar for the 14th. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: Yeah, she's continuing as planned, nothing on hold. Possible new patients: Not really, no other candidates right now. I have the main points. Are we ready to finish?    [close | 35157 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 2752 ms]

written: [{"id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "outcome": "still_open", "words": "Okay - still waiting on Blue Cross for both.", "taken": false}]
problems: []
record: {"asked": ["greet_ready", "id_who", "id_lookup", "id_confirm_match", "opener_broad", "current_patient_status", "other_patients", "no_candidate_barrier", "insertion_scheduled", "site_and_support", "challenge_sweep", "profile_criteria", "profile_post_bcg", "account_barrier_1", "pause", "account_barrier_1", "close"], "taken": [], "wants_to_stop": false, "cases": [{"who": "one on INLEXZO", "phase": "M", "count": 1}], "flags": [], "outcomes": {"greet_ready": "yes", "id_confirm_match": "yes", "other_patients": "none", "insertion_scheduled": "scheduled", "account_barrier_1": "still_open", "close": "yes"}, "account_barriers": [{"slot": 1, "id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "mine": true, "about_doctor": false, "when": "in September", "label": "the prior authorization item", "documented": "Prior authorization for INLEXZO pending with Blue Cross Blue Shield of Illinois for the first two patients; payer requested additional TURBT pathology documentation.", "as_of": "2026-09-08", "source": "rep call note"}], "confirmed": true}