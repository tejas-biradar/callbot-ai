# didnt_get_to_it  (PASS)

    BOT: Hello Carlos, how's your day going? Ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Okay, thanks. Who did you meet with, and what was the account name and location?    [id_who | 3999 ms]
    REP: Dr. Elena Marsh
    BOT: Thanks. Let me look up the physician in the physician record. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 1790 ms]
    REP: Yes, that's her.
    BOT: What are the key notes on treatment paradigm, account barriers, and whether there are current or upcoming INLEXZO cases?    [opener_broad | 34006 ms]
    REP: One patient on INLEXZO, no issues.
    BOT: Noted - I've captured that. Besides the current INLEXZO patient, did Doctor Marsh mention any other possible patients, and are they still on BCG or post BCG failure?    [other_patients | 15315 ms]
    REP: Not really, no other candidates right now.
    BOT: Any barriers right now that are preventing Doctor Marsh from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 6973 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: You said: "Mostly just no BCG-unresponsive patients right now". Do you know the planned site, and is any day-of or prep support needed?    [site_and_support | 45832 ms]
    REP: In the office, and they're good, no support needed.
    BOT: Got it. Any challenges that could affect that upcoming dose, like symptoms, access, shipment, or training?    [challenge_sweep | 35484 ms]
    REP: Nope, nothing else.
    BOT: Got it. More broadly, what patient profile does Doctor Marsh connect with INLEXZO?    [profile_criteria | 19901 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: Understood. Does Doctor Marsh usually try anything before INLEXZO once the post-BCG status is clear?    [profile_post_bcg | 8836 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: Okay, thanks. Earlier you logged the Blue Cross prior authorization still pending for the first two patients. Any update on that from this visit?    [account_barrier_1 | 9807 ms]
    REP: Didn't get to it today, ran out of time.
    BOT: Okay - I'll keep it as a topic for your next visit. To recap: Dr. Elena Marsh at Lakeshore Urology Associates. 1 started. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: One patient on INLEXZO, no issues. Possible new patients: Not really, no other candidates right now. For your next visit: the Blue Cross prior authorization still pending for the first two patients. I have the main points. Are we ready to finish?    [close | 3173 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 2347 ms]

written: [{"id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "outcome": "no_update", "words": "Didn't get to it today, ran out of time.", "taken": false}]
problems: []
record: {"asked": ["greet_ready", "id_who", "id_lookup", "id_confirm_match", "opener_broad", "other_patients", "no_candidate_barrier", "site_and_support", "challenge_sweep", "profile_criteria", "profile_post_bcg", "account_barrier_1", "close"], "taken": [], "wants_to_stop": false, "cases": [{"who": "patient on INLEXZO", "phase": "M", "count": 1}], "flags": [], "outcomes": {"greet_ready": "yes", "id_confirm_match": "yes", "other_patients": "none", "account_barrier_1": "no_update", "close": "yes"}, "account_barriers": [{"slot": 1, "id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "mine": true, "about_doctor": false, "when": "in September", "label": "the prior authorization item", "documented": "Prior authorization for INLEXZO pending with Blue Cross Blue Shield of Illinois for the first two patients; payer requested additional TURBT pathology documentation.", "as_of": "2026-09-08", "source": "rep call note"}], "confirmed": true}