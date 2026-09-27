# disputed  (PASS)

    BOT: Hello Carlos, do you have a minute to capture the call notes?
    REP: Yeah, ready.
    BOT: Who did you meet with, and what was the account name and location?    [id_who | 4681 ms]
    REP: Dr. Elena Marsh, Lakeshore
    BOT: Got it. Let me look up the physician in the HCP roster. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 1060 ms]
    REP: Yes, that's her.
    BOT: Got it. What did the HCP share about how INLEXZO fits in practice, whether there are eligible cases, and what may be slowing adoption?    [opener_broad | 3992 ms]
    REP: One on INLEXZO, fine.
    BOT: Noted - I've captured that. Is that current patient continuing INLEXZO as planned, or is anything still on hold?    [current_patient_status | 39236 ms]
    REP: Yeah, she's continuing as planned, nothing on hold.
    BOT: Besides the current INLEXZO patient, did Doctor Marsh mention any other possible patients, or only this patient continuing?    [other_patients | 11783 ms]
    REP: Not really, no other candidates right now.
    BOT: Got it. Any barriers right now that are preventing Doctor Marsh from starting INLEXZO on a new patient, or is it simply no eligible patients at the moment?    [no_candidate_barrier | 5669 ms]
    REP: Mostly just no BCG-unresponsive patients right now.
    BOT: Okay. Do they have an INLEXZO dose or insertion already scheduled for the current patient?    [insertion_scheduled | 49388 ms]
    REP: Next dose is on the calendar for the 14th.
    BOT: Got it. Where will that take place, and is any day-of or prep support needed?    [site_and_support | 6679 ms]
    REP: In the office, and they're good, no support needed.
    BOT: You mentioned they are good and no support is needed. Any other challenges or concerns to note for this account?    [challenge_sweep | 7752 ms]
    REP: Nope, nothing else.
    BOT: Got it. What did Doctor Marsh say about which patients are appropriate for INLEXZO?    [profile_criteria | 12928 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: How does Doctor Marsh think through options once BCG is no longer working?    [profile_post_bcg | 26237 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: Okay, thanks. Earlier you logged the Blue Cross prior authorization still pending for the first two patients. Any update on that from this visit?    [account_barrier_1 | 7696 ms]
    REP: We never had a PA issue there, that must be a different account.
    BOT: Noted - I've captured that. To recap: Dr. Elena Marsh at Lakeshore Urology Associates. 1 started. Scheduled: Next dose is on the calendar for the 14th. Why no candidate: Mostly just no BCG-unresponsive patients right now. Current patient: Yeah, she's continuing as planned, nothing on hold. Possible new patients: Not really, no other candidates right now. Are we ready to close this note?    [close | 3904 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 3598 ms]

written: [{"id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "outcome": "disputed", "words": "We never had a PA issue there, that must be a different account.", "taken": false}]
problems: []