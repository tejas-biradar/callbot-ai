# resolved_record  (PASS)

    BOT: Hello Sofia, do you have a minute to capture the call notes?
    REP: Yeah, ready.
    BOT: Who did you meet with, and what was the account name and location?    [id_who | 4261 ms]
    REP: Dr. Patricia Guerrero at Gulf Coast Urology
    BOT: Got it. Let me check the HCP roster for that physician. I found Dr. Patricia Guerrero affiliated with Gulf Coast Urology in Houston, TX. Is that the same HCP and account you visited?    [id_confirm_match | 2258 ms]
    REP: Yes, that's her.
    BOT: Okay. What came up around treatment paradigm, practical barriers, and current or upcoming INLEXZO patient opportunities for this HCP?    [opener_broad | 4078 ms]
    REP: One on INLEXZO, fine.
    BOT: Noted - one patient is doing fine on INLEXZO. Besides the current INLEXZO patient, did Doctor Guerrero mention any other possible patients, and are they still on BCG or post BCG failure?    [other_patients | 13674 ms]
    REP: Not really, no other candidates right now.
    BOT: Understood. Any barriers right now that are preventing Doctor Guerrero from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 17534 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Understood - there are no other candidates right now. Understood - there are no other candidates right now. Any challenges that could affect that upcoming dose, like symptoms, access, shipment, or training?    [challenge_sweep | 33939 ms]
    REP: Nope, nothing else.
    BOT: Got it. What did Doctor Guerrero say about which patients are appropriate for INLEXZO?    [profile_criteria | 29934 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: Understood. How does Doctor Guerrero think through options once BCG is no longer working?    [profile_post_bcg | 9525 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: To recap: Dr. Patricia Guerrero at Gulf Coast Urology. 1 started. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: One on INLEXZO, fine. Possible new patients: Not really, no other candidates right now. Are we ready to wrap up this note?    [close | 3959 ms]
    REP: Yep, close it out.
    BOT: Thanks Sofia. The note is closed.    [closed | 3922 ms]

written: []
problems: []
record: {"asked": ["greet_ready", "id_who", "id_lookup", "id_confirm_match", "opener_broad", "other_patients", "no_candidate_barrier", "challenge_sweep", "profile_criteria", "profile_post_bcg", "close"], "taken": [], "wants_to_stop": false, "cases": [{"who": "the one on INLEXZO", "phase": "M", "count": 1}], "flags": [], "outcomes": {"greet_ready": "yes", "id_confirm_match": "yes", "other_patients": "none", "close": "yes"}, "account_barriers": [], "confirmed": true}