# hold_on  (PASS)

    BOT: Hi Carlos, hope your day is going well. Ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Understood. Who did you meet with, and what was the account name and location?    [id_who | 5160 ms]
    REP: Dr. Elena Marsh at Lakeshore
    BOT: Let me look up the physician in the account records. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 1607 ms]
    REP: Yes, that's her.
    BOT: Got it. What information did you learn about this HCP's treatment approach, any barriers, and any current or future INLEXZO patient opportunities?    [opener_broad | 5559 ms]
    REP: One on INLEXZO, all fine.
    BOT: Noted - I've captured that. Is that current patient continuing INLEXZO as planned, or is anything still on hold?    [current_patient_status | 38283 ms]
    REP: Yeah, she's continuing as planned, nothing on hold.
    BOT: Thanks. Besides the current INLEXZO patient, did Doctor Marsh mention any other possible patients, or only this patient continuing?    [other_patients | 9047 ms]
    REP: Not really, no other candidates right now.
    BOT: Any barriers right now that are preventing Doctor Marsh from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 4240 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Understood - the patient is continuing as planned with nothing on hold. Where will that take place, and is any day-of or prep support needed?    [site_and_support | 52130 ms]
    REP: In the office, and they're good, no support needed.
    BOT: Any challenges that could affect that upcoming dose, like symptoms, access, shipment, or training?    [challenge_sweep | 16857 ms]
    REP: Nope, nothing else.
    BOT: Okay. More broadly, what patient profile does Doctor Marsh connect with INLEXZO?    [profile_criteria | 27120 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: How does Doctor Marsh think through options once BCG is no longer working?    [profile_post_bcg | 9505 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: Earlier you logged the Blue Cross prior authorization still pending for the first two patients. Any update on that from this visit?    [account_barrier_1 | 4823 ms]
    REP: Hang on, let me pull up my notes.
    BOT: We can pause here. Tell me when you are ready.    [pause | 3307 ms]
    REP: Okay, I'm back.
    BOT: Coming back to my question - Earlier you logged the Blue Cross prior authorization still pending for the first two patients. Any update on that from this visit?    [account_barrier_1 | 4703 ms]
    REP: Okay - still waiting on Blue Cross for both.
    BOT: Noted - still open. To recap: Dr. Elena Marsh at Lakeshore Urology Associates. 1 started. Scheduled: she's continuing as planned, nothing on hold. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: Yeah, she's continuing as planned, nothing on hold. Possible new patients: Not really, no other candidates right now. Are we ready to wrap up this note?    [close | 3853 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 3476 ms]

written: [{"id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "outcome": "still_open", "words": "Okay - still waiting on Blue Cross for both.", "taken": false}]
problems: []