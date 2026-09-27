# disputed  (PASS)

    BOT: Hi Carlos, how was your day? Ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Understood. Who did you meet with, and what was the account name and location?    [id_who | 4913 ms]
    REP: Dr. Elena Marsh, Lakeshore
    BOT: Okay, thanks. One moment while I check the HCP roster. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 2304 ms]
    REP: Yes, that's her.
    BOT: What should I capture about their treatment approach, patient activity, and any barriers related to INLEXZO?    [opener_broad | 5150 ms]
    REP: One on INLEXZO, fine.
    BOT: Okay. Is that current patient continuing INLEXZO as planned, or is anything still on hold?    [current_patient_status | 6885 ms]
    REP: Yeah, she's continuing as planned, nothing on hold.
    BOT: Got it. Besides the current INLEXZO patient, did Doctor Marsh mention any other possible patients, and are they still on BCG or post BCG failure?    [other_patients | 8762 ms]
    REP: Not really, no other candidates right now.
    BOT: Thanks. Any barriers right now that are preventing Doctor Marsh from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 5677 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Thanks. Do they have an INLEXZO dose or insertion already scheduled for the current patient?    [insertion_scheduled | 32804 ms]
    REP: Next dose is on the calendar for the 14th.
    BOT: Thanks. Where will that take place, and is any day-of or prep support needed?    [site_and_support | 7921 ms]
    REP: In the office, and they're good, no support needed.
    BOT: Thanks. Any challenges that could affect that upcoming dose, like symptoms, access, shipment, or training?    [challenge_sweep | 11537 ms]
    REP: Nope, nothing else.
    BOT: Okay. More broadly, what patient profile does Doctor Marsh connect with INLEXZO?    [profile_criteria | 39008 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: Got it. How does Doctor Marsh think through options once BCG is no longer working?    [profile_post_bcg | 9297 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: Got it. Earlier you logged the Blue Cross prior authorization still pending for the first two patients. Any update on that from this visit?    [account_barrier_1 | 8376 ms]
    REP: We never had a PA issue there, that must be a different account.
    BOT: Noted - no prior authorization issues at that account. To recap: Dr. Elena Marsh at Lakeshore Urology Associates. 1 started. Scheduled: Next dose is on the calendar for the 14th. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: Yeah, she's continuing as planned, nothing on hold. Possible new patients: Not really, no other candidates right now. Should I close the note here?    [close | 3237 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 3520 ms]

written: [{"id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "outcome": "disputed", "words": "We never had a PA issue there, that must be a different account.", "taken": false}]
problems: []
record: {"asked": ["greet_ready", "id_who", "id_lookup", "id_confirm_match", "opener_broad", "current_patient_status", "other_patients", "no_candidate_barrier", "insertion_scheduled", "site_and_support", "challenge_sweep", "profile_criteria", "profile_post_bcg", "account_barrier_1", "close"], "taken": [], "wants_to_stop": false, "cases": [{"who": "One on INLEXZO", "phase": "M", "count": 1}], "flags": [], "outcomes": {"greet_ready": "yes", "id_confirm_match": "yes", "other_patients": "none", "insertion_scheduled": "scheduled", "account_barrier_1": "disputed", "close": "yes"}, "account_barriers": [{"slot": 1, "id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "mine": true, "about_doctor": false, "when": "in September", "label": "the prior authorization item", "documented": "Prior authorization for INLEXZO pending with Blue Cross Blue Shield of Illinois for the first two patients; payer requested additional TURBT pathology documentation.", "as_of": "2026-09-08", "source": "rep call note"}], "confirmed": true}