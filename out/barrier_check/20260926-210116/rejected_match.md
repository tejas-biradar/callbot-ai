# rejected_match  (PASS)

    BOT: Hi Carlos, good to connect. Ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Okay. Who did you meet with, and what was the account name and location?    [id_who | 6851 ms]
    REP: Dr. Elena Marsh
    BOT: Thanks. Let me look up the physician in the account records. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 2709 ms]
    REP: No, that's not the right office - she's at Northwestern now.
    BOT: Understood. What city and state was the account in?    [id_city_state | 2479 ms]
    REP: Nothing more on that.
    BOT: I will capture Dr. Elena Marsh at Northwestern as provided. Is that correct?    [id_confirm_as_provided | 2807 ms]
    REP: Nothing more on that.
    BOT: What are the key notes on treatment paradigm, account barriers, and whether there are current or upcoming INLEXZO cases?    [opener_broad | 7040 ms]
    REP: One on INLEXZO, fine.
    BOT: Understood. Is that current patient continuing INLEXZO as planned, or is anything still on hold?    [current_patient_status | 17597 ms]
    REP: Yeah, she's continuing as planned, nothing on hold.
    BOT: Okay. Besides the current INLEXZO patient, did Doctor Marsh mention any other possible patients, and are they still on BCG or post BCG failure?    [other_patients | 9882 ms]
    REP: Not really, no other candidates right now.
    BOT: Thanks. Any barriers right now that are preventing Doctor Marsh from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 17319 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Thanks. Do they have an INLEXZO dose or insertion already scheduled for the current patient?    [insertion_scheduled | 10160 ms]
    REP: Next dose is on the calendar for the 14th.
    BOT: Okay. Where will that take place, and is any day-of or prep support needed?    [site_and_support | 8210 ms]
    REP: In the office, and they're good, no support needed.
    BOT: Okay, thanks. Any challenges that could affect that upcoming dose, like symptoms, access, shipment, or training?    [challenge_sweep | 15314 ms]
    REP: Nope, nothing else.
    BOT: More broadly, what patient profile does Doctor Marsh connect with INLEXZO?    [profile_criteria | 10466 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: How does Doctor Marsh think through options once BCG is no longer working?    [profile_post_bcg | 19884 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: To recap: Dr. Elena Marsh at Northwestern. 1 started. Scheduled: Next dose is on the calendar for the 14th. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: Yeah, she's continuing as planned, nothing on hold. Possible new patients: Not really, no other candidates right now. Are we ready to close this note?    [close | 3922 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 4077 ms]

written: []
problems: []
record: {"asked": ["greet_ready", "id_who", "id_lookup", "id_confirm_match", "id_city_state", "id_confirm_as_provided", "opener_broad", "current_patient_status", "other_patients", "no_candidate_barrier", "insertion_scheduled", "site_and_support", "challenge_sweep", "profile_criteria", "profile_post_bcg", "close"], "taken": [], "wants_to_stop": false, "cases": [{"who": "One on INLEXZO", "phase": "M", "count": null}], "flags": [], "outcomes": {"greet_ready": "yes", "id_confirm_match": "no", "other_patients": "none", "insertion_scheduled": "scheduled", "close": "yes"}, "account_barriers": [{"slot": 1, "id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "mine": true, "about_doctor": false, "when": "in September", "label": "the prior authorization item", "documented": "Prior authorization for INLEXZO pending with Blue Cross Blue Shield of Illinois for the first two patients; payer requested additional TURBT pathology documentation.", "as_of": "2026-09-08", "source": "rep call note"}], "confirmed": false}