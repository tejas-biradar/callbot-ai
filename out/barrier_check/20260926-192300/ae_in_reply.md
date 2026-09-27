# ae_in_reply  (PASS)

    BOT: Hi Carlos, good to connect. Ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Who did you meet with, and what was the account name and location?    [id_who | 9191 ms]
    REP: Dr. Elena Marsh at Lakeshore
    BOT: Let me check the physician record for that physician. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 2388 ms]
    REP: Yes, that's her.
    BOT: Okay, thanks. What are the key notes on treatment paradigm, account barriers, and whether there are current or upcoming INLEXZO cases?    [opener_broad | 22651 ms]
    REP: One on INLEXZO, fine.
    BOT: Noted - INLEXZO account status is fine. Besides the current INLEXZO patient, did Doctor Marsh mention any other possible patients, and are they still on BCG or post BCG failure?    [other_patients | 13366 ms]
    REP: Not really, no other candidates right now.
    BOT: Any barriers right now that are preventing Doctor Marsh from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 3725 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Got it. Do they have any INLEXZO insertion procedure scheduled right now?    [insertion_scheduled | 13258 ms]
    REP: Next dose is on the calendar for the 14th.
    BOT: Where will that take place, and is any day-of or prep support needed?    [site_and_support | 6817 ms]
    REP: In the office, and they're good, no support needed.
    BOT: You mentioned they're good and no support is needed. Any other challenges or concerns to note for this account?    [challenge_sweep | 30637 ms]
    REP: Nope, nothing else.
    BOT: Thanks. More broadly, what patient profile does Doctor Marsh connect with INLEXZO?    [profile_criteria | 18655 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: Okay, thanks. How does Doctor Marsh think through options once BCG is no longer working?    [profile_post_bcg | 6164 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: Got it. Earlier you logged the Blue Cross prior authorization still pending for the first two patients. Any update on that from this visit?    [account_barrier_1 | 10126 ms]
    REP: Still pending. Oh, and her patient had pretty bad bladder spasms after the last instillation.
    BOT: Noted - still open. Has the adverse event been reported through the appropriate company channel?    [ae_reported | 14069 ms]
    REP: Yes, I reported it through the safety line right after.
    BOT: To recap: Dr. Elena Marsh at Lakeshore Urology Associates. 1 started. Scheduled: Next dose is on the calendar for the 14th. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: One on INLEXZO, fine. Possible new patients: Not really, no other candidates right now. An adverse event came up: Yes, I reported it through the safety line right after. I also noted 1 other point you mentioned. I have the main points. Are we ready to finish?    [close | 4021 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 2722 ms]

written: [{"id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "outcome": "still_open", "words": "Still pending. Oh, and her patient had pretty bad bladder spasms after the last instillation.", "taken": false}]
problems: []