# rejected_match  (PASS)

    BOT: Hi Carlos, how was your day? Ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Who did you meet with, and what was the account name and location?    [id_who | 5578 ms]
    REP: Dr. Elena Marsh
    BOT: Okay, thanks. Give me a second to check the HCP roster for that HCP. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 33917 ms]
    REP: No, that's not the right office - she's at Northwestern now.
    BOT: What city and state was the account in?    [id_city_state | 4041 ms]
    REP: Nothing more on that.
    BOT: Okay. I will capture Dr. Elena Marsh at Northwestern as provided. Is that correct?    [id_confirm_as_provided | 1496 ms]
    REP: Nothing more on that.
    BOT: What should I capture about their treatment approach, patient activity, and any barriers related to INLEXZO?    [opener_broad | 4461 ms]
    REP: One on INLEXZO, fine.
    BOT: Noted - I've captured that. Is that current patient continuing INLEXZO as planned, or is anything still on hold?    [current_patient_status | 15059 ms]
    REP: Yeah, she's continuing as planned, nothing on hold.
    BOT: Got it. Besides the current INLEXZO patient, did Doctor Marsh mention any other possible patients, and are they still on BCG or post BCG failure?    [other_patients | 6687 ms]
    REP: Not really, no other candidates right now.
    BOT: Thanks. Any barriers right now that are preventing Doctor Marsh from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 37654 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Do they have an INLEXZO dose or insertion already scheduled for the current patient?    [insertion_scheduled | 6799 ms]
    REP: Next dose is on the calendar for the 14th.
    BOT: Thanks. Where will that take place, and is any day-of or prep support needed?    [site_and_support | 9846 ms]
    REP: In the office, and they're good, no support needed.
    BOT: You mentioned nothing is on hold and no support is needed. Any other challenges or concerns to note for this account?    [challenge_sweep | 42438 ms]
    REP: Nope, nothing else.
    BOT: Understood. More broadly, what patient profile does Doctor Marsh connect with INLEXZO?    [profile_criteria | 4643 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: How does Doctor Marsh think through options once BCG is no longer working?    [profile_post_bcg | 8886 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: To recap: Dr. Elena Marsh at Northwestern. 1 started. Scheduled: Next dose is on the calendar for the 14th. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: Yeah, she's continuing as planned, nothing on hold. Possible new patients: Not really, no other candidates right now. Are we ready to close this note?    [close | 4019 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 3578 ms]

written: []
problems: []
record: {"asked": ["greet_ready", "id_who", "id_lookup", "id_confirm_match", "id_city_state", "id_confirm_as_provided", "opener_broad", "current_patient_status", "other_patients", "no_candidate_barrier", "insertion_scheduled", "site_and_support", "challenge_sweep", "profile_criteria", "profile_post_bcg", "close"], "taken": [], "wants_to_stop": false, "cases": [{"who": "One on INLEXZO", "phase": "M", "count": 1}], "flags": [], "outcomes": {"greet_ready": "yes", "id_confirm_match": "no", "other_patients": "none", "insertion_scheduled": "scheduled", "close": "yes"}, "account_barriers": [{"slot": 1, "id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "mine": true, "about_doctor": false, "when": "in September", "label": "the prior authorization item", "documented": "Prior authorization for INLEXZO pending with Blue Cross Blue Shield of Illinois for the first two patients; payer requested additional TURBT pathology documentation.", "as_of": "2026-09-08", "source": "rep call note"}], "confirmed": false}