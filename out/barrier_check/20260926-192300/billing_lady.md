# billing_lady  (FAIL)

    BOT: Hello Carlos, ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Thanks. Who did you meet with, and what was the account name and location?    [id_who | 37695 ms]
    REP: Dr. Marsh, Lakeshore Urology in Chicago
    BOT: Understood. What's the doctor's first and last name?    [id_name | 23643 ms]
    REP: Dr. Marsh, Lakeshore Urology in Chicago
    BOT: Got it. Let me check the HCP roster for that physician. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 2139 ms]
    REP: Yes, that's her.
    BOT: Okay. What information did you learn about this HCP's treatment approach, any barriers, and any current or future INLEXZO patient opportunities?    [opener_broad | 4173 ms]
    REP: One on INLEXZO, doing fine.
    BOT: Okay. Is that current patient continuing INLEXZO as planned, or is anything still on hold?    [current_patient_status | 10411 ms]
    REP: Yeah, she's continuing as planned, nothing on hold.
    BOT: Besides the current INLEXZO patient, did Doctor Marsh mention any other possible patients, or only this patient continuing?    [other_patients | 21971 ms]
    REP: Not really, no other candidates right now.
    BOT: Any barriers right now that are preventing Doctor Marsh from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 6175 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Do they have an INLEXZO dose or insertion already scheduled for the current patient?    [insertion_scheduled | 9818 ms]
    REP: Next dose is on the calendar for the 14th.
    BOT: Thanks. Where will that take place, and is any day-of or prep support needed?    [site_and_support | 7049 ms]
    REP: In the office, and they're good, no support needed.
    BOT: Any challenges that could affect that upcoming dose, like symptoms, access, shipment, or training?    [challenge_sweep | 48832 ms]
    REP: Nope, nothing else.
    BOT: What did Doctor Marsh say about which patients are appropriate for INLEXZO?    [profile_criteria | 14547 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: Okay. Does Doctor Marsh usually try anything before INLEXZO once the post-BCG status is clear?    [profile_post_bcg | 15046 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: Okay, thanks. Earlier you logged the Blue Cross prior authorization still pending for the first two patients. Any update on that from this visit?    [account_barrier_1 | 12795 ms]
    REP: Talked to the billing lady, not the doc - she said they're still waiting on Blue Cross.
    BOT: Noted - still open. To recap: Dr. Elena Marsh at Lakeshore Urology Associates. 1 started. Scheduled: Next dose is on the calendar for the 14th. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: Yeah, she's continuing as planned, nothing on hold. Possible new patients: Not really, no other candidates right now. I have the main points. Are we ready to finish?    [close | 3869 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 3720 ms]

written: [{"id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "outcome": "still_open", "words": "Talked to the billing lady, not the doc - she said they're still waiting on Blue Cross.", "taken": false}]
problems: ['1 model call(s) FAILED - not a valid run']