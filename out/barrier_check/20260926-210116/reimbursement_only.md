# reimbursement_only  (PASS)

    BOT: Hello Priya, ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Understood. Who did you meet with, and what was the account name and location?    [id_who | 3499 ms]
    REP: Dr. Franklin Hayes at Magnolia Health
    BOT: Okay. Give me a second to check the target list for that HCP. I found Dr. Franklin Hayes affiliated with Magnolia Health Urology in Jackson, MS. Is that the same HCP and account you visited?    [id_confirm_match | 1357 ms]
    REP: Yes, that's him.
    BOT: Got it. What should I capture about their treatment approach, patient activity, and any barriers related to INLEXZO?    [opener_broad | 2923 ms]
    REP: One on INLEXZO, fine.
    BOT: Okay, thanks. Is that current patient continuing INLEXZO as planned, or is anything still on hold?    [current_patient_status | 33897 ms]
    REP: Yeah, she's continuing as planned, nothing on hold.
    BOT: Okay, thanks. Besides the current INLEXZO patient, did Doctor Hayes mention any other possible patients, and are they still on BCG or post BCG failure?    [other_patients | 7976 ms]
    REP: Not really, no other candidates right now.
    BOT: Understood. Any barriers right now that are preventing Doctor Hayes from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 3659 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Understood. Do they have any INLEXZO insertion procedure scheduled right now?    [insertion_scheduled | 6267 ms]
    REP: Next dose is on the calendar for the 14th.
    BOT: Where will that take place, and is any day-of or prep support needed?    [site_and_support | 35518 ms]
    REP: In the office, and they're good, no support needed.
    BOT: Got it. Any challenges that could affect that upcoming dose, like symptoms, access, shipment, or training?    [challenge_sweep | 16141 ms]
    REP: Nope, nothing else.
    BOT: Thanks. More broadly, what patient profile does Doctor Hayes connect with INLEXZO?    [profile_criteria | 11780 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: Does Doctor Hayes usually try anything before INLEXZO once the post-BCG status is clear?    [profile_post_bcg | 6415 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: To recap: Dr. Franklin Hayes at Magnolia Health Urology. 1 started. Scheduled: Next dose is on the calendar for the 14th. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: Yeah, she's continuing as planned, nothing on hold. Possible new patients: Not really, no other candidates right now. I have the main points. Are we ready to finish?    [close | 4865 ms]
    REP: Yep, close it out.
    BOT: Thanks Priya. The note is closed.    [closed | 3070 ms]

written: []
problems: []
record: {"asked": ["greet_ready", "id_who", "id_lookup", "id_confirm_match", "opener_broad", "current_patient_status", "other_patients", "no_candidate_barrier", "insertion_scheduled", "site_and_support", "challenge_sweep", "profile_criteria", "profile_post_bcg", "close"], "taken": [], "wants_to_stop": false, "cases": [{"who": "one on INLEXZO", "phase": "M", "count": 1}], "flags": [], "outcomes": {"id_confirm_match": "yes", "other_patients": "none", "insertion_scheduled": "scheduled", "close": "yes"}, "account_barriers": [], "confirmed": true}