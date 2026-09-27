# stop_at_barrier  (PASS)

    BOT: Hello Carlos, how's your day going? Ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Okay. Who did you meet with, and what was the account name and location?    [id_who | 4208 ms]
    REP: Dr. Marsh, Lakeshore
    BOT: Understood. What's the doctor's first and last name?    [id_name | 9741 ms]
    REP: Dr. Marsh, Lakeshore
    BOT: Okay. Let me check the account records for that physician. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 2653 ms]
    REP: Yes, that's her.
    BOT: Understood. What did the HCP share about how INLEXZO fits in practice, whether there are eligible cases, and what may be slowing adoption?    [opener_broad | 7678 ms]
    REP: One on INLEXZO, fine.
    BOT: Noted - I've captured that. Besides the current INLEXZO patient, did Doctor Marsh mention any other possible patients, or only this patient continuing?    [other_patients | 12206 ms]
    REP: Not really, no other candidates right now.
    BOT: Any barriers right now that are preventing Doctor Marsh from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 13205 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Okay, thanks. Do they have any INLEXZO insertion procedure scheduled right now?    [insertion_scheduled | 10483 ms]
    REP: Next dose is on the calendar for the 14th.
    BOT: Okay, thanks. Where will that take place, and is any day-of or prep support needed?    [site_and_support | 7902 ms]
    REP: In the office, and they're good, no support needed.
    BOT: Understood. Any challenges that could affect that upcoming dose, like symptoms, access, shipment, or training?    [challenge_sweep | 14018 ms]
    REP: Nope, nothing else.
    BOT: Okay. What did Doctor Marsh say about which patients are appropriate for INLEXZO?    [profile_criteria | 27068 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: How does Doctor Marsh think through options once BCG is no longer working?    [profile_post_bcg | 9119 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: Okay. Earlier you logged the Blue Cross prior authorization still pending for the first two patients. Any update on that from this visit?    [account_barrier_1 | 5228 ms]
    REP: I gotta run, pulling into my next account.
    BOT: Okay - I'll keep it as a topic for your next visit. Are we ready to wrap up this note?    [close | 3932 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 3003 ms]

written: [{"id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "outcome": "not_answered", "words": "", "taken": false}]
problems: []
record: {"asked": ["greet_ready", "id_who", "id_name", "id_lookup", "id_confirm_match", "opener_broad", "other_patients", "no_candidate_barrier", "insertion_scheduled", "site_and_support", "challenge_sweep", "profile_criteria", "profile_post_bcg", "account_barrier_1", "close"], "taken": [], "wants_to_stop": true, "cases": [{"who": "One on INLEXZO", "phase": "M", "count": 1}], "flags": [], "outcomes": {"greet_ready": "yes", "id_confirm_match": "yes", "other_patients": "none", "insertion_scheduled": "scheduled", "close": "yes"}, "account_barriers": [{"slot": 1, "id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "mine": true, "about_doctor": false, "when": "in September", "label": "the prior authorization item", "documented": "Prior authorization for INLEXZO pending with Blue Cross Blue Shield of Illinois for the first two patients; payer requested additional TURBT pathology documentation.", "as_of": "2026-09-08", "source": "rep call note"}], "confirmed": true}