# partly  (PASS)

    BOT: Hello Carlos, do you have a minute to capture the call notes?
    REP: Yeah, ready.
    BOT: Who did you meet with, and what was the account name and location?    [id_who | 4937 ms]
    REP: Dr. Marsh at Lakeshore
    BOT: What's the doctor's first and last name?    [id_name | 3610 ms]
    REP: Dr. Marsh at Lakeshore
    BOT: Let me look up the physician in the account records. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 1458 ms]
    REP: Yes, that's her.
    BOT: Got it. What should I capture about their treatment approach, patient activity, and any barriers related to INLEXZO?    [opener_broad | 4256 ms]
    REP: One on INLEXZO, going fine.
    BOT: Noted - I've captured that. Is that current patient continuing INLEXZO as planned, or is anything still on hold?    [current_patient_status | 13061 ms]
    REP: Yeah, she's continuing as planned, nothing on hold.
    BOT: Okay. Besides the current INLEXZO patient, did Doctor Marsh mention any other possible patients, or only this patient continuing?    [other_patients | 35686 ms]
    REP: Not really, no other candidates right now.
    BOT: Okay, thanks. Any barriers right now that are preventing Doctor Marsh from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 8754 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Okay. Do they have any INLEXZO insertion procedure scheduled right now?    [insertion_scheduled | 8417 ms]
    REP: Next dose is on the calendar for the 14th.
    BOT: Okay. Where will that take place, and is any day-of or prep support needed?    [site_and_support | 9347 ms]
    REP: In the office, and they're good, no support needed.
    BOT: Any challenges that could affect that upcoming dose, like symptoms, access, shipment, or training?    [challenge_sweep | 46122 ms]
    REP: Nope, nothing else.
    BOT: Understood. What did Doctor Marsh say about which patients are appropriate for INLEXZO?    [profile_criteria | 19002 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: Okay. How does Doctor Marsh think through options once BCG is no longer working?    [profile_post_bcg | 4877 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: Thanks. Earlier you logged the Blue Cross prior authorization still pending for the first two patients. Any update on that from this visit?    [account_barrier_1 | 35616 ms]
    REP: One of them got approved, the other one's still sitting with Blue Cross.
    BOT: Noted - partly sorted, I'll keep it open. To recap: Dr. Elena Marsh at Lakeshore Urology Associates. 1 started. Scheduled: Next dose is on the calendar for the 14th. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: Yeah, she's continuing as planned, nothing on hold. Possible new patients: Not really, no other candidates right now. Are we ready to wrap up this note?    [close | 3117 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 4261 ms]

written: [{"id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "outcome": "partly_resolved", "words": "One of them got approved, the other one's still sitting with Blue Cross.", "taken": false}]
problems: []