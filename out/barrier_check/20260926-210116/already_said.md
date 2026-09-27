# already_said  (PASS)

    BOT: Hello Carlos, do you have a minute to capture the call notes?
    REP: Yeah, ready.
    BOT: Okay. Who did you meet with, and what was the account name and location?    [id_who | 14831 ms]
    REP: Dr. Elena Marsh, Lakeshore Urology
    BOT: Understood. Let me look up the physician in the target list. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 3078 ms]
    REP: Yes, that's her.
    BOT: Okay. What information did you learn about this HCP's treatment approach, any barriers, and any current or future INLEXZO patient opportunities?    [opener_broad | 14027 ms]
    REP: Good visit. One patient on INLEXZO doing fine, and the Blue Cross prior auth for the first two finally came through last Tuesday, both approved.
    BOT: Okay, thanks. Which patient is moving next, and what is still pending?    [pipeline_next_status | 28522 ms]
    REP: Nothing more on that.
    BOT: Understood. Is there a specific upcoming insertion timing already on the calendar, and where does the insertion take place?    [insertion_timing_site | 19487 ms]
    REP: Mid next month, in the office.
    BOT: Thanks. What support, if any, did they ask for before the procedure?    [insertion_support | 7769 ms]
    REP: No, they're set.
    BOT: You said: "No, they're set". More broadly, what patient profile does Doctor Marsh connect with INLEXZO?    [profile_criteria | 22373 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: Okay, thanks. How does Doctor Marsh think through options once BCG is no longer working?    [profile_post_bcg | 29886 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: Okay, thanks. Are there any challenges that could impact the upcoming procedure, like cost, prior authorization, coverage, AE education, or logistics?    [challenge_sweep | 39699 ms]
    REP: Nope, nothing else.
    BOT: Understood - I'll note the prior authorization item on the account's file as resolved. To recap: Dr. Elena Marsh at Lakeshore Urology Associates. 1 started. Next patient: Nothing more on that. Timing and site: Mid next month, in the office. Barriers: the Blue Cross prior auth for the first two finally came through last Tuesday, both approved. Nothing more on that. No, they're set. Are we ready to wrap up this note?    [close | 14091 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 4215 ms]

written: [{"id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "outcome": "resolved", "words": "One patient on INLEXZO doing fine, and the Blue Cross prior auth for the first two finally came through last Tuesday, both approved.", "taken": true}]
problems: []
record: {"asked": ["greet_ready", "id_who", "id_lookup", "id_confirm_match", "opener_broad", "pipeline_next_status", "insertion_timing_site", "insertion_support", "profile_criteria", "profile_post_bcg", "challenge_sweep", "close"], "taken": ["pipeline_barriers", "account_barrier_1"], "wants_to_stop": false, "cases": [{"who": "patient on INLEXZO doing fine", "phase": "M", "count": 1}, {"who": "first two patients with Blue Cross prior auth approved", "phase": "C", "count": 2}], "flags": [], "outcomes": {"greet_ready": "yes", "id_confirm_match": "yes", "pipeline_next_status": "none_moving", "account_barrier_1": "resolved", "close": "yes"}, "account_barriers": [{"slot": 1, "id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "mine": true, "about_doctor": false, "when": "in September", "label": "the prior authorization item", "documented": "Prior authorization for INLEXZO pending with Blue Cross Blue Shield of Illinois for the first two patients; payer requested additional TURBT pathology documentation.", "as_of": "2026-09-08", "source": "rep call note"}], "confirmed": true}