# already_said  (PASS)

    BOT: Hello Carlos, how's your day going? Ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Understood. Who did you meet with, and what was the account name and location?    [id_who | 4102 ms]
    REP: Dr. Elena Marsh, Lakeshore Urology
    BOT: Understood. Let me look up the physician in the physician record. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 3650 ms]
    REP: Yes, that's her.
    BOT: Okay, thanks. What came up around treatment paradigm, practical barriers, and current or upcoming INLEXZO patient opportunities for this HCP?    [opener_broad | 3476 ms]
    REP: Good visit. One patient on INLEXZO doing fine, and the Blue Cross prior auth for the first two finally came through last Tuesday, both approved.
    BOT: Noted - I've captured that. Which patient is moving next, and what is still pending?    [pipeline_next_status | 43586 ms]
    REP: Nothing more on that.
    BOT: Got it. Is there a specific upcoming insertion timing already on the calendar, and where does the insertion take place?    [insertion_timing_site | 13259 ms]
    REP: Mid next month, in the office.
    BOT: What support, if any, did they ask for before the procedure?    [insertion_support | 7577 ms]
    REP: No, they're set.
    BOT: Understood - the prior auths came through and nothing more is pending. What did Doctor Marsh say about which patients are appropriate for INLEXZO?    [profile_criteria | 37070 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: Understood. How does Doctor Marsh think through options once BCG is no longer working?    [profile_post_bcg | 6927 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: You said: "No, they're set". Any other challenges or concerns to note for this account?    [challenge_sweep | 16062 ms]
    REP: Nope, nothing else.
    BOT: You said: "the Blue Cross prior auth for the first two finally came through last Tuesday, both approved". To recap: Dr. Elena Marsh at Lakeshore Urology Associates. 1 started. Next patient: Nothing more on that. Timing and site: Mid next month, in the office. Barriers: the Blue Cross prior auth for the first two finally came through last Tuesday, both approved. Nothing more on that. No, they're set. Are we ready to close this note?    [close | 50307 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 4945 ms]

written: [{"id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "outcome": "resolved", "words": "the Blue Cross prior auth for the first two finally came through last Tuesday, both approved.", "taken": true}]
problems: []