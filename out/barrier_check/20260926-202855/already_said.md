# already_said  (PASS)

    BOT: Hi Carlos, good to connect. Ready to capture the call notes?
    REP: Yeah, ready.
    BOT: Okay. Who did you meet with, and what was the account name and location?    [id_who | 7006 ms]
    REP: Dr. Elena Marsh, Lakeshore Urology
    BOT: Okay, thanks. Let me check the account records for that physician. I found Dr. Elena Marsh affiliated with Lakeshore Urology Associates in Chicago, IL. Is that the same HCP and account you visited?    [id_confirm_match | 2109 ms]
    REP: Yes, that's her.
    BOT: Okay, thanks. What information did you learn about this HCP's treatment approach, any barriers, and any current or future INLEXZO patient opportunities?    [opener_broad | 2789 ms]
    REP: Good visit. One patient on INLEXZO doing fine, and the Blue Cross prior auth for the first two finally came through last Tuesday, both approved.
    BOT: Thanks. What is the status of the next identified patients?    [pipeline_next_status | 49133 ms]
    REP: Nothing more on that.
    BOT: Noted - no further information to add on that topic. Is there a specific upcoming insertion timing already on the calendar, and where does the insertion take place?    [insertion_timing_site | 56990 ms]
    REP: Mid next month, in the office.
    BOT: What support, if any, did they ask for before the procedure?    [insertion_support | 7866 ms]
    REP: No, they're set.
    BOT: Okay, thanks. Any barriers or delays to starting INLEXZO for the next patients?    [pipeline_barriers | 57682 ms]
    REP: Nothing more on that.
    BOT: Thanks. More broadly, what patient profile does Doctor Marsh connect with INLEXZO?    [profile_criteria | 4722 ms]
    REP: BCG-unresponsive CIS, pretty much by the label.
    BOT: Okay, thanks. Does Doctor Marsh usually try anything before INLEXZO once the post-BCG status is clear?    [profile_post_bcg | 5556 ms]
    REP: Usually cystectomy first, then options like INLEXZO if the patient declines.
    BOT: You said: "No, they're set". Any other challenges or concerns to note for this account?    [challenge_sweep | 42121 ms]
    REP: Nope, nothing else.
    BOT: Understood - I'll note the prior authorization item on the account's file as resolved. To recap: Dr. Elena Marsh at Lakeshore Urology Associates. 1 started. Next patient: Nothing more on that. Timing and site: Mid next month, in the office. Barriers: Nothing more on that. I also noted 1 other point you mentioned. Are we ready to close this note?    [close | 17439 ms]
    REP: Yep, close it out.
    BOT: Thanks Carlos. The note is closed.    [closed | 3704 ms]

written: [{"id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "outcome": "resolved", "words": "the Blue Cross prior auth for the first two finally came through last Tuesday, both approved.", "taken": true}]
problems: []
record: {"asked": ["greet_ready", "id_who", "id_lookup", "id_confirm_match", "opener_broad", "pipeline_next_status", "insertion_timing_site", "insertion_support", "pipeline_barriers", "profile_criteria", "profile_post_bcg", "challenge_sweep", "close"], "taken": ["pipeline_next_status", "account_barrier_1"], "wants_to_stop": false, "cases": [{"who": "One patient on INLEXZO doing fine", "phase": "M", "count": 1}, {"who": "the first two", "phase": "C", "count": 2}], "flags": [], "outcomes": {"greet_ready": "yes", "id_confirm_match": "yes", "pipeline_next_status": "none_moving", "account_barrier_1": "resolved", "close": "yes"}, "account_barriers": [{"slot": 1, "id": "bar_01a", "account_id": "acct_us_uro_01", "say": "the Blue Cross prior authorization still pending for the first two patients", "mine": true, "about_doctor": false, "when": "in September", "label": "the prior authorization item", "documented": "Prior authorization for INLEXZO pending with Blue Cross Blue Shield of Illinois for the first two patients; payer requested additional TURBT pathology documentation.", "as_of": "2026-09-08", "source": "rep call note"}], "confirmed": true}