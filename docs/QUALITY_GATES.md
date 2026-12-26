# Quality gates

One command decides whether a change may merge or a version may ship:

```bash
make gate
make gate-release
```

`make gate` runs on every pull request (`.github/workflows/quality-gates.yml`). `make gate-release` adds the container image and
the Databricks workspace. Both write `backend/qa/out/report.md` and end with **GO** or **NO-GO**. A GO still needs a person's
approval. To repeat a single gate: `cd backend && python -m qa.gates pr --only uat`.

First time: `pip install --require-hashes -r backend/requirements-dev.txt`, `python -m playwright install chromium`, `make data`.

| Gate | What it proves | Blocks when |
|---|---|---|
| lint | no known bug patterns or unsafe calls | any finding |
| secrets | no credential in a file or anywhere in the git history | any match |
| generated | grants and data model documents match the code | a difference |
| dependencies | every version is locked with a hash, none has a known vulnerability | Python: any; npm: high or critical |
| quick-start | the README's install line, in an empty environment, is enough for a question and a follow-up | anything missing |
| ui-build | the web app type-checks and builds | an error |
| tests | unit, integration and security tests | a failure, or coverage under 88% |
| regression | the 136 labelled questions | a question that used to pass fails, or a question disappears |
| engines | the built-in and LangGraph engines answer the same | a difference |
| uat | ten user tasks in a real browser, with screenshots | a failure or any browser error |
| recovery | the server is killed in the middle of a run, restarted, and the run resumed | another answer, or finished work repeated |
| load | 16 people asking at once, then 60 | an unanswered question, p95 over 10 s, a slow dashboard, or an overload that is not refused cleanly |
| image (release) | the container builds, starts, answers, serves the web app, is not root | any of these |
| databricks-access (release) | each agent's own login reads its tables and no others | any difference |
| databricks-app (release) | 41 answers identical to local; each audit record of a run is in the workspace table | any difference |

The load limits are what a user should never see, with room for slow CI machines. They are not performance claims.

## The QA and UAT agent
`.claude/agents/qa-uat.md` runs the gates, looks for what they miss, and writes the report. In Claude Code: "use the qa-uat agent on
this branch". It can turn a GO into a NO-GO with something it reproduced, never the reverse. It has no edit tools and is told not to
commit, approve, merge or deploy.

## Decisions
| Decision | Why | Alternative |
|---|---|---|
| Exit codes give the verdict, the agent adds judgement | a model that can talk itself into a GO is not a gate | an agent that decides: flexible, but not repeatable |
| The baseline lists the 10 known failures by name | "92% pass" can hide a new failure behind a new pass | a pass-rate threshold |
| A gate that could not run counts as failed | a missing credential must not look like success | skip it |
| One runner, used by people, the agent and CI | the result is the same everywhere | separate CI steps |
| Access rules in the API, with 404 for someone else's run | the agents' own rules (the gateway) say nothing about which person may read an answer | row filters: need a deployed state store, see below |
| Refuse with 429 above a limit | waiting made everyone slow: with 60 people the median was 3.6 s | a queue: worth it with more than one server |
| Requests, runs and lost audit records as Prometheus metrics; one JSON log line per API call, without question or user | works on any platform; MLflow already traces what happens inside a run | OpenTelemetry collector: one more service to run |

## Found and fixed (2026-12-25)
Each was reproduced first, and has a test in `backend/tests/test_platform.py`.

| Finding | Now |
|---|---|
| Any user could read and resume another user's run, and see everyone's questions and emails in the audit log | owner or operator only |
| A card number typed into a question was stored in four places | masked before anything sees it |
| Database error text reached the browser | error type and a reference; details in the server log |
| Audit records never reached Databricks: the table did not exist and the failure was silent | table created, copy checked end to end, losses shown by `/api/ready` |
| After a restart the first page said "Business is healthy. No active incidents" while the monitor was still catching up (minutes on a warehouse) | says that it is still checking |
| No limit on runs, no overall time limit | limits, 429, timeout |
| A crashed run stayed "running" forever; single-agent runs were missing from the run list | every run ends with its outcome |
| No security headers; another website could trigger actions | headers, cross-site POST refused |
| No lock file, readiness check, metrics or retention | added |

## Measured
One server process, 4 cores, local DuckDB, stand-in planner, light question (two specialists). Not a warehouse or Claude measurement.

| People at once | Before Phase 7 | With limits | With limits and faster saves |
|---|---|---|---|
| 1 | 0.13 s | 0.10 s / 0.12 s | 0.03 s / 0.04 s |
| 16 | not measured | 0.86 s / 1.06 s | 0.33 s / 0.37 s |
| 60 | 3.64 s / 4.10 s, all accepted | 0.95 s / 1.09 s for those accepted; the rest get 429 | 0.50 s / 0.57 s for those accepted; the rest get 429 |
| Runs per second, 16 at once | not measured | 17 | 46 |

Each cell is median / p95. What changed is in [WALKTHROUGH.md](WALKTHROUGH.md#bottlenecks-found-and-fixed).

## Before a production deployment
Not done, and a GO does not cover it:
1. **State that survives.** Databricks Apps lose local files on a restart, so runs, alerts and conversations need Postgres or Lakebase
   (`FINAGENT_PG_DSN`). The Postgres path is tested, Lakebase is not.
2. **The bundle and the Databricks App have never been deployed**, and the app's source folder does not include the built web app.
3. **Claude is not measured** as planner and judge; every gate uses the stand-in.
4. **One tenant.** Client separation needs row filters in Unity Catalog.
5. **Set `FINAGENT_OPERATORS`**, `FINAGENT_AGENT_IDENTITY=service_principal`, a schedule for the retention script, and an alert on `/api/ready`.
6. **More than one server** needs the limits and the live-run list in the shared store; they are per process today.

## Make the gate mandatory
GitHub: Settings, Branches, add a rule for `main`, tick "Require status checks to pass before merging" and choose `gates`.
