# doctor_level  (PASS)

    BOT: Hi Carlos, how was your day? Ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Who did you meet with, and what was the account name and location?    [id_who | 10536 ms]
    REP: Dr. Grace Whitaker at Riverbend Surgery Center in Columbus
    BOT: Understood. One moment while I check the target list. I found Dr. Grace Whitaker affiliated with Riverbend Surgery Center in Columbus, OH. Is that the same HCP and account you visited?    [id_confirm_match | 2276 ms]
    REP: Yes.
    BOT: What did the HCP share about how INLEXZO fits in practice, whether there are eligible cases, and what may be slowing adoption?    [opener_broad | 4943 ms]
    REP: Saw Dr. Whitaker, one patient on INLEXZO, doing well.
    BOT: Noted - one patient is doing well on the medication. Besides the current INLEXZO patient, did Doctor Whitaker mention any other possible patients, and are they still on BCG or post BCG failure?    [other_patients | 32373 ms]
    REP: Not really, no other candidates right now.
    BOT: Got it. Any barriers right now that are preventing Doctor Whitaker from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 4157 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: You said: "Mostly just no BCG-unresponsive patients right now". Do you know the planned site, and is any day-of or prep support needed?    [site_and_support | 31147 ms]
    REP: In the office, and they're good, no support needed.
    BOT: You mentioned the patient is doing well and no support is needed. Any other challenges or concerns to note for this account?    [challenge_sweep | 12257 ms]
    REP: Nope, nothing else.
    BOT: Okay. What did Doctor Whitaker say about which patients are appropriate for INLEXZO?    [profile_criteria | 10980 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: Thanks. How does Doctor Whitaker think through options once BCG is no longer working?    [profile_post_bcg | 10004 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: Okay. Earlier you logged the nursing team still needing insertion and removal training. Any update on that from Doctor Whitaker?    [account_barrier_1 | 7840 ms]
    REP: The in-service is booked for next Thursday, so nearly there.
    BOT: Noted - still open. To recap: Dr. Grace Whitaker at Riverbend Surgery Center. 1 started. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: one patient on INLEXZO, doing well. Possible new patients: Not really, no other candidates right now. Should I close the note here?    [close | 3951 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 2817 ms]

written: [{"id": "bar_02c", "account_id": "acct_us_uro_02", "say": "the nursing team still needing insertion and removal training", "outcome": "still_open", "words": "The in-service is booked for next Thursday, so nearly there.", "taken": false}]
problems: []