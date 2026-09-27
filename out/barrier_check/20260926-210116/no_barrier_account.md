# no_barrier_account  (PASS)

    BOT: Hi Carlos, hope your day is going well. Ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Understood. Who did you meet with, and what was the account name and location?    [id_who | 5624 ms]
    REP: Dr. Nathan Greer at Hudson Valley Urology
    BOT: Okay, thanks. Let me check the account records for that physician. I found Dr. Nathan Greer affiliated with Hudson Valley Urology in Albany, NY. Is that the same HCP and account you visited?    [id_confirm_match | 2458 ms]
    REP: Yes, that's him.
    BOT: Okay. What information did you learn about this HCP's treatment approach, any barriers, and any current or future INLEXZO patient opportunities?    [opener_broad | 6163 ms]
    REP: One on INLEXZO, fine.
    BOT: Thanks. Is that current patient continuing INLEXZO as planned, or is anything still on hold?    [current_patient_status | 36050 ms]
    REP: Yeah, she's continuing as planned, nothing on hold.
    BOT: Okay. Besides the current INLEXZO patient, did Doctor Greer mention any other possible patients, and are they still on BCG or post BCG failure?    [other_patients | 8424 ms]
    REP: Not really, no other candidates right now.
    BOT: Thanks. Any barriers right now that are preventing Doctor Greer from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 5111 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Got it. Do they have an INLEXZO dose or insertion already scheduled for the current patient?    [insertion_scheduled | 6567 ms]
    REP: Next dose is on the calendar for the 14th.
    BOT: Understood. Where will that take place, and is any day-of or prep support needed?    [site_and_support | 33083 ms]
    REP: In the office, and they're good, no support needed.
    BOT: You said: "they're good, no support needed". Any other challenges or concerns to note for this account?    [challenge_sweep | 14176 ms]
    REP: Nope, nothing else.
    BOT: Got it. More broadly, what patient profile does Doctor Greer connect with INLEXZO?    [profile_criteria | 6158 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: Understood. How does Doctor Greer think through options once BCG is no longer working?    [profile_post_bcg | 7035 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: To recap: Dr. Nathan Greer at Hudson Valley Urology. 1 started. Scheduled: Next dose is on the calendar for the 14th. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: Yeah, she's continuing as planned, nothing on hold. Possible new patients: Not really, no other candidates right now. Are we ready to wrap up this note?    [close | 3361 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 4800 ms]

written: []
problems: []
record: {"asked": ["greet_ready", "id_who", "id_lookup", "id_confirm_match", "opener_broad", "current_patient_status", "other_patients", "no_candidate_barrier", "insertion_scheduled", "site_and_support", "challenge_sweep", "profile_criteria", "profile_post_bcg", "close"], "taken": [], "wants_to_stop": false, "cases": [{"who": "One on INLEXZO, fine", "phase": "M", "count": 1}], "flags": [], "outcomes": {"greet_ready": "yes", "id_confirm_match": "yes", "other_patients": "none", "insertion_scheduled": "scheduled", "close": "yes"}, "account_barriers": [], "confirmed": true}