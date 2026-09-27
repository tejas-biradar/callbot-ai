# partly  (PASS)

    BOT: Hi Carlos, good to connect. Ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Okay, thanks. Who did you meet with, and what was the account name and location?    [id_who | 3030 ms]
    REP: Dr. Marsh at Lakeshore
    BOT: Understood. What's the doctor's first and last name?    [id_name | 4724 ms]
    REP: Dr. Marsh at Lakeshore
    BOT: Okay. Let me check the physician record for that physician. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 1283 ms]
    REP: Yes, that's her.
    BOT: Got it. What should I capture about their treatment approach, patient activity, and any barriers related to INLEXZO?    [opener_broad | 4008 ms]
    REP: One on INLEXZO, going fine.
    BOT: Noted - I've captured that. Is that current patient continuing INLEXZO as planned, or is anything still on hold?    [current_patient_status | 41422 ms]
    REP: Yeah, she's continuing as planned, nothing on hold.
    BOT: Okay. Besides the current INLEXZO patient, did Doctor Marsh mention any other possible patients, or only this patient continuing?    [other_patients | 7773 ms]
    REP: Not really, no other candidates right now.
    BOT: Understood. Any barriers right now that are preventing Doctor Marsh from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 7029 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Thanks. Do they have any INLEXZO insertion procedure scheduled right now?    [insertion_scheduled | 6667 ms]
    REP: Next dose is on the calendar for the 14th.
    BOT: Got it. Where will that take place, and is any day-of or prep support needed?    [site_and_support | 26114 ms]
    REP: In the office, and they're good, no support needed.
    BOT: You mentioned nothing is on hold, they are good with no support needed. Any other challenges or concerns to note for this account?    [challenge_sweep | 24838 ms]
    REP: Nope, nothing else.
    BOT: Understood. What did Doctor Marsh say about which patients are appropriate for INLEXZO?    [profile_criteria | 7391 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: Okay. How does Doctor Marsh think through options once BCG is no longer working?    [profile_post_bcg | 4011 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: Got it. Earlier you logged the Blue Cross prior authorization still pending for the first two patients. Any update on that from this visit?    [account_barrier_1 | 27607 ms]
    REP: One of them got approved, the other one's still sitting with Blue Cross.
    BOT: Noted - partly sorted, I'll keep it open. To recap: Dr. Elena Marsh at Lakeshore Urology Associates. 1 started. Scheduled: Next dose is on the calendar for the 14th. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: Yeah, she's continuing as planned, nothing on hold. Possible new patients: Not really, no other candidates right now. Are we ready to wrap up this note?    [close | 4531 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 3814 ms]

written: [{"id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "outcome": "partly_resolved", "words": "One of them got approved, the other one's still sitting with Blue Cross.", "taken": false}]
problems: []
record: {"asked": ["greet_ready", "id_who", "id_name", "id_lookup", "id_confirm_match", "opener_broad", "current_patient_status", "other_patients", "no_candidate_barrier", "insertion_scheduled", "site_and_support", "challenge_sweep", "profile_criteria", "profile_post_bcg", "account_barrier_1", "close"], "taken": [], "wants_to_stop": false, "cases": [{"who": "one on INLEXZO, going fine", "phase": "M", "count": 1}], "flags": [], "outcomes": {"greet_ready": "yes", "id_confirm_match": "yes", "other_patients": "none", "insertion_scheduled": "scheduled", "account_barrier_1": "partly_resolved", "close": "yes"}, "account_barriers": [{"slot": 1, "id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "mine": true, "about_doctor": false, "when": "in September", "label": "the prior authorization item", "documented": "Prior authorization for INLEXZO pending with Blue Cross Blue Shield of Illinois for the first two patients; payer requested additional TURBT pathology documentation.", "as_of": "2026-09-08", "source": "rep call note"}], "confirmed": true}