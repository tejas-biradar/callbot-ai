# Docs

**Start with the [root README](../README.md).** It covers what the project is, set-up, how to run both flows (the
server, the `/ui` page and the CLI), tests and the code layout. This folder holds the detail:

| Folder / file | What's in it |
|---|---|
| [`FASTAPI.md`](FASTAPI.md) | the service: setup, start-up, container, testing, every endpoint with examples, the debrief's payloads, troubleshooting, before real users |
| [`API_FOR_UI.md`](API_FOR_UI.md) | a brief for building a UI: every endpoint a UI needs, request/response shapes, streaming, errors, a suggested layout |
| [`ACCOUNT_BARRIERS.md`](ACCOUNT_BARRIERS.md) | barriers documented at accounts: the rules, the review, and (appendix) the fixture fields, settings and API - used by both flows |
| [`precall/PRECALL.md`](precall/PRECALL.md) | the **pre-call prep**: the conversation, how a reply becomes the plan, endpoints, CLI, HCPs to try, what is open |
| [`precall/CODE_WALKTHROUGH.md`](precall/CODE_WALKTHROUGH.md) | one pre-call prep through the code, file by file |
| [`postcall/DEBRIEF_SOLUTION_DESIGN.md`](postcall/DEBRIEF_SOLUTION_DESIGN.md) | the **post-call debrief**'s design |
| [`postcall/CODE_WALKTHROUGH.md`](postcall/CODE_WALKTHROUGH.md) | one debrief call through the code, file by file |
| [`postcall/DOMAIN_FLOW.md`](postcall/DOMAIN_FLOW.md) | the domain team's flow requests and how they were built (barriers up front, the follow-up budget) |
| [`postcall/nbq/README.md`](postcall/nbq/README.md) | the domain team's CLI guide, scripted calls (`scripts/`) and labelling sheets (`labelling/`) |
| [`postcall/SLM_PLAN.md`](postcall/SLM_PLAN.md) | replacing the hosted models with in-house ones (the data science plan) |
| [`legacy/`](legacy/) | the first post-call core: [LEGACY_GUIDE.md](legacy/LEGACY_GUIDE.md) (React cockpit, API examples, tools), [SOLUTION_DESIGN.md](legacy/SOLUTION_DESIGN.md), [ARCHITECTURE_DIAGRAM.md](legacy/ARCHITECTURE_DIAGRAM.md) |
