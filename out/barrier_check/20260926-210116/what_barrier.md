# what_barrier  (PASS)

    BOT: Hello Carlos, do you have a minute to capture the call notes?
    REP: Yeah, ready.
    BOT: Okay, thanks. Who did you meet with, and what was the account name and location?    [id_who | 25014 ms]
    REP: Dr. Marsh at Lakeshore
    BOT: What's the doctor's first and last name?    [id_name | 15889 ms]
    REP: Dr. Marsh at Lakeshore
    BOT: Let me look up the physician in the HCP roster. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 1969 ms]
    REP: Yes, that's her.
    BOT: Okay, thanks. What came up around treatment paradigm, practical barriers, and current or upcoming INLEXZO patient opportunities for this HCP?    [opener_broad | 4288 ms]
    REP: One on INLEXZO, fine.
    BOT: Is that current patient continuing INLEXZO as planned, or is anything still on hold?    [current_patient_status | 13668 ms]
    REP: Yeah, she's continuing as planned, nothing on hold.
    BOT: Besides the current INLEXZO patient, did Doctor Marsh mention any other possible patients, and are they still on BCG or post BCG failure?    [other_patients | 28674 ms]
    REP: Not really, no other candidates right now.
    BOT: Okay, thanks. Any barriers right now that are preventing Doctor Marsh from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 3920 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Do they have any INLEXZO insertion procedure scheduled right now?    [insertion_scheduled | 18379 ms]
    REP: Next dose is on the calendar for the 14th.
    BOT: Thanks. Where will that take place, and is any day-of or prep support needed?    [site_and_support | 7659 ms]
    REP: In the office, and they're good, no support needed.
    BOT: You mentioned they are good with no support needed. Any other challenges or concerns to note for this account?    [challenge_sweep | 32943 ms]
    REP: Nope, nothing else.
    BOT: What did Doctor Marsh say about which patients are appropriate for INLEXZO?    [profile_criteria | 18360 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: Okay. How does Doctor Marsh think through options once BCG is no longer working?    [profile_post_bcg | 9232 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: Earlier you logged the Blue Cross prior authorization still pending for the first two patients. Any update on that from this visit?    [account_barrier_1 | 6649 ms]
    REP: Sorry, which barrier?
    BOT: I mean the item on the account's file: the Blue Cross prior authorization still pending for the first two patients, logged in September. Earlier you logged the Blue Cross prior authorization still pending for the first two patients. Any update on that from this visit?    [account_barrier_1 | 28283 ms]
    REP: Oh right, the PA. Still pending.
    BOT: Noted - still open. To recap: Dr. Elena Marsh at Lakeshore Urology Associates. 1 started. Scheduled: Next dose is on the calendar for the 14th. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: Yeah, she's continuing as planned, nothing on hold. Possible new patients: Not really, no other candidates right now. Should I close the note here?    [close | 4959 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 2871 ms]

written: [{"id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "outcome": "still_open", "words": "Oh right, the PA. Still pending.", "taken": false}]
problems: []
record: {"asked": ["greet_ready", "id_who", "id_name", "id_lookup", "id_confirm_match", "opener_broad", "current_patient_status", "other_patients", "no_candidate_barrier", "insertion_scheduled", "site_and_support", "challenge_sweep", "profile_criteria", "profile_post_bcg", "account_barrier_1", "account_barrier_1", "close"], "taken": [], "wants_to_stop": false, "cases": [{"who": "One on INLEXZO", "phase": "M", "count": 1}], "flags": [], "outcomes": {"greet_ready": "yes", "id_confirm_match": "yes", "other_patients": "none", "insertion_scheduled": "scheduled", "account_barrier_1": "still_open", "close": "yes"}, "account_barriers": [{"slot": 1, "id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "mine": true, "about_doctor": false, "when": "in September", "label": "the prior authorization item", "documented": "Prior authorization for INLEXZO pending with Blue Cross Blue Shield of Illinois for the first two patients; payer requested additional TURBT pathology documentation.", "as_of": "2026-09-08", "source": "rep call note"}], "confirmed": true}