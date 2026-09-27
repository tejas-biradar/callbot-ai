# stale_record  (PASS)

    BOT: Hi Priya, how was your day? Ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Who did you meet with, and what was the account name and location?    [id_who | 2864 ms]
    REP: Dr. Hannah Lindqvist at Cascade Urology
    BOT: Got it. One moment while I check the physician record. I found Dr. Hannah Lindqvist affiliated with Cascade Urology Partners in Portland, OR. Is that the same HCP and account you visited?    [id_confirm_match | 1639 ms]
    REP: Yes, that's her.
    BOT: Okay, thanks. What did the HCP share about how INLEXZO fits in practice, whether there are eligible cases, and what may be slowing adoption?    [opener_broad | 3979 ms]
    REP: One on INLEXZO, fine.
    BOT: Noted - I've captured that. Besides the current INLEXZO patient, did Doctor Lindqvist mention any other possible patients, and are they still on BCG or post BCG failure?    [other_patients | 12898 ms]
    REP: Not really, no other candidates right now.
    BOT: Okay, thanks. Any barriers right now that are preventing Doctor Lindqvist from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 7387 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Got it. Do they have an INLEXZO dose or insertion already scheduled for the current patient?    [insertion_scheduled | 28932 ms]
    REP: Next dose is on the calendar for the 14th.
    BOT: Where will that take place, and is any day-of or prep support needed?    [site_and_support | 10768 ms]
    REP: In the office, and they're good, no support needed.
    BOT: Okay. Any challenges that could affect that upcoming dose, like symptoms, access, shipment, or training?    [challenge_sweep | 8628 ms]
    REP: Nope, nothing else.
    BOT: What did Doctor Lindqvist say about which patients are appropriate for INLEXZO?    [profile_criteria | 5883 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: Okay. Does Doctor Lindqvist usually try anything before INLEXZO once the post-BCG status is clear?    [profile_post_bcg | 34788 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: To recap: Dr. Hannah Lindqvist at Cascade Urology Partners. 1 started. Scheduled: Next dose is on the calendar for the 14th. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: One on INLEXZO, fine. Possible new patients: Not really, no other candidates right now. Are we ready to close this note?    [close | 6167 ms]
    REP: Yep, close it out.
    BOT: Thanks Priya. The note is closed.    [closed | 2278 ms]

written: []
problems: []
record: {"asked": ["greet_ready", "id_who", "id_lookup", "id_confirm_match", "opener_broad", "other_patients", "no_candidate_barrier", "insertion_scheduled", "site_and_support", "challenge_sweep", "profile_criteria", "profile_post_bcg", "close"], "taken": [], "wants_to_stop": false, "cases": [{"who": "the patient on INLEXZO", "phase": "M", "count": 1}], "flags": [], "outcomes": {"greet_ready": "yes", "id_confirm_match": "yes", "other_patients": "none", "insertion_scheduled": "scheduled", "close": "yes"}, "account_barriers": [], "confirmed": true}