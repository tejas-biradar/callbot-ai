# different_barrier  (PASS)

    BOT: Hello Carlos, ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Okay. Who did you meet with, and what was the account name and location?    [id_who | 50581 ms]
    REP: Dr. Marsh at Lakeshore Urology
    BOT: Okay, thanks. What's the doctor's first and last name?    [id_name | 27096 ms]
    REP: Dr. Marsh at Lakeshore Urology
    BOT: Thanks. One moment while I check the HCP roster. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 2610 ms]
    REP: Yes, that's her.
    BOT: Got it. What should I capture about their treatment approach, patient activity, and any barriers related to INLEXZO?    [opener_broad | 10947 ms]
    REP: One on INLEXZO, stable.
    BOT: Is that current patient continuing INLEXZO as planned, or is anything still on hold?    [current_patient_status | 11592 ms]
    REP: Yeah, she's continuing as planned, nothing on hold.
    BOT: Understood. Besides the current INLEXZO patient, did Doctor Marsh mention any other possible patients, or only this patient continuing?    [other_patients | 11119 ms]
    REP: Not really, no other candidates right now.
    BOT: Understood. Any barriers right now that are preventing Doctor Marsh from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 5551 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Okay. Do they have an INLEXZO dose or insertion already scheduled for the current patient?    [insertion_scheduled | 32451 ms]
    REP: Next dose is on the calendar for the 14th.
    BOT: Where will that take place, and is any day-of or prep support needed?    [site_and_support | 7391 ms]
    REP: In the office, and they're good, no support needed.
    BOT: You mentioned nothing is on hold, they're good, no support needed. Any other challenges or concerns to note for this account?    [challenge_sweep | 34426 ms]
    REP: Nope, nothing else.
    BOT: What did Doctor Marsh say about which patients are appropriate for INLEXZO?    [profile_criteria | 5857 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: How does Doctor Marsh think through options once BCG is no longer working?    [profile_post_bcg | 8057 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: Thanks. Earlier you logged the Blue Cross prior authorization still pending for the first two patients. Any update on that from this visit?    [account_barrier_1 | 6021 ms]
    REP: Nothing new on that one, but the office manager says chair time for procedures is getting tight.
    BOT: Okay - I'll keep it as a topic for your next visit. To recap: Dr. Elena Marsh at Lakeshore Urology Associates. 1 started. Scheduled: Next dose is on the calendar for the 14th. Why no candidate: Mostly just no BCG-unresponsive patients right now. Future barrier: chair time for procedures is getting tight. Current patient: Yeah, she's continuing as planned, nothing on hold. For your next visit: the Blue Cross prior authorization still pending for the first two patients. Should I close out the note now?    [close | 6766 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 3109 ms]

written: [{"id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "outcome": "no_update", "words": "Nothing new on that one, but the office manager says chair time for procedures is getting tight.", "taken": false}]
problems: []