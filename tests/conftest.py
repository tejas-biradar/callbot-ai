"""Test-session guard: force EVERY model role to the offline `mock` provider.

`pytest` must be fully offline — no test may hit a real model API. The local `.env`
sets real providers for some roles (e.g. `CLASSIFIER_PROVIDER=openai`,
`INCALL_PROVIDER=openai`); without this guard, tests that build a system but don't
explicitly pin every provider would silently make real API calls (slow, flaky,
nondeterministic). Setting these in `os.environ` here overrides `.env` (env vars
take precedence over the dotenv file in pydantic-settings) while still letting a
test pass an explicit provider kwarg if it ever needs to.
"""

from __future__ import annotations

import os

for _var in (
    "LARGE_PROVIDER",
    "SMALL_PROVIDER",
    "CLASSIFIER_PROVIDER",
    "EXTRACTOR_PROVIDER",
    "INCALL_PROVIDER",
    "WRITEBACK_PROVIDER",
    # the debrief core's conversation reader. Missing here since it was added, which went unnoticed until the start-up
    # warm-up sent a request through it: a real network call from an offline test, and a 45 s wait.
    "MEMORY_PROVIDER",
):
    os.environ[_var] = "mock"

# The local `.env` may switch the API to the tree-walk core (DIALOGUE_CORE=debrief). Tests of the
# legacy pipeline must not inherit that; the debrief API test opts in through its own Settings.
os.environ["DIALOGUE_CORE"] = "legacy"

# A demo pack (DEMO_PACK in .env, callbot/demo/) swaps the product the tests were written for; the tests run on the real
# one. Its own tests switch it on explicitly.
os.environ["DEMO_PACK"] = ""
