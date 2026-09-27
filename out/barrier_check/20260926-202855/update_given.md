# update_given  (PASS)

    BOT: Hi Carlos, hope your day is going well. Ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Okay, thanks. Who did you meet with, and what was the account name and location?    [id_who | 2904 ms]
    REP: Dr. Elena Marsh at Lakeshore Urology in Chicago
    BOT: Let me check the HCP roster for that physician. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 2203 ms]
    REP: Yes, that's her.
    BOT: Thanks. What did the HCP share about how INLEXZO fits in practice, whether there are eligible cases, and what may be slowing adoption?    [opener_broad | 4742 ms]
    REP: Saw Dr. Marsh, she's got one patient on INLEXZO, second instillation went fine.
    BOT: Noted - the doctor has one patient on INLEXZO with a successful second instillation. Is that current patient continuing INLEXZO as planned, or is anything still on hold?    [current_patient_status | 18611 ms]
    REP: Yeah, she's continuing as planned, nothing on hold.
    BOT: Besides the current INLEXZO patient, did Doctor Marsh mention any other possible patients, or only this patient continuing?    [other_patients | 45279 ms]
    REP: Not really, no other candidates right now.
    BOT: Understood. Any barriers right now that are preventing Doctor Marsh from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 7264 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Do they have any INLEXZO insertion procedure scheduled right now?    [insertion_scheduled | 14441 ms]
    REP: Next dose is on the calendar for the 14th.
    BOT: Got it. Where will that take place, and is any day-of or prep support needed?    [site_and_support | 38110 ms]
    REP: In the office, and they're good, no support needed.
    BOT: You mentioned they are good and no support is needed. Any other challenges or concerns to note for this account?    [challenge_sweep | 55372 ms]
    REP: Nope, nothing else.
    BOT: Okay, thanks. More broadly, what patient profile does Doctor Marsh connect with INLEXZO?    [profile_criteria | 6429 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: How does Doctor Marsh think through options once BCG is no longer working?    [profile_post_bcg | 4380 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: Understood. Earlier you logged the Blue Cross prior authorization still pending for the first two patients. Any update on that from this visit?    [account_barrier_1 | 2952 ms]
    REP: They resubmitted the pathology last week, Blue Cross still hasn't come back.
    BOT: Noted - still open. To recap: Dr. Elena Marsh at Lakeshore Urology Associates. 1 started. Scheduled: Next dose is on the calendar for the 14th. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: Yeah, she's continuing as planned, nothing on hold. Possible new patients: Not really, no other candidates right now. Are we ready to wrap up this note?    [close | 3162 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 2374 ms]

written: [{"id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "outcome": "still_open", "words": "They resubmitted the pathology last week, Blue Cross still hasn't come back.", "taken": false}]
problems: []
record: {"asked": ["greet_ready", "id_who", "id_lookup", "id_confirm_match", "opener_broad", "current_patient_status", "other_patients", "no_candidate_barrier", "insertion_scheduled", "site_and_support", "challenge_sweep", "profile_criteria", "profile_post_bcg", "account_barrier_1", "close"], "taken": [], "wants_to_stop": false, "cases": [{"who": "one patient on INLEXZO, second instillation went fine", "phase": "M", "count": 1}], "flags": [], "outcomes": {"greet_ready": "yes", "id_confirm_match": "yes", "other_patients": "none", "insertion_scheduled": "scheduled", "account_barrier_1": "still_open", "close": "yes"}, "account_barriers": [{"slot": 1, "id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "mine": true, "about_doctor": false, "when": "in September", "label": "the prior authorization item", "documented": "Prior authorization for INLEXZO pending with Blue Cross Blue Shield of Illinois for the first two patients; payer requested additional TURBT pathology documentation.", "as_of": "2026-09-08", "source": "rep call note"}], "confirmed": true}