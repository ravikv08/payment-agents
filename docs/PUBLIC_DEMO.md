# The public demo

`Dockerfile.vercel` builds a copy of FinAgent that anyone with the link can use. It has no keys: synthetic data in DuckDB and the
deterministic stand-in instead of Claude, and every page says so.

## Put it online (once, about five clicks)
1. Open https://vercel.com/new and import `ravikv08/payment-agents`.
2. Keep the root directory as the repository root. Vercel finds `Dockerfile.vercel` by itself; if it asks for a framework, choose Container.
3. Add no environment variables. The settings are in the image, and the server refuses to start with any others.
4. Deploy. Every later merge to `main` updates the link.

If the page does not load after a successful build, set the environment variable `PORT` to `8080` in the project settings and redeploy:
some hosts do not let a non-root process use port 80.

## What protects it (`FINAGENT_AUTH=demo`)
| Risk | Control |
|---|---|
| A stranger spends money or reaches a warehouse | The server does not start in demo mode with a Claude key in use, a Databricks backend or a Genie space |
| Someone deploys it publicly in another mode | On Vercel the server starts in demo mode only |
| Visitors see each other's questions | Each browser gets a random cookie; runs and audit records belong to that visitor. The cookie itself is never stored, only a hash |
| A visitor changes what others see | Nobody is an operator. Alert status, notes and monitor controls are off, and a question asked from an alert is not attached to it |
| Too many requests | 10 questions and 300 requests a minute per address, 2 runs at once per visitor, 8 per server, 60 seconds per run |

The limits are counted per server process, so with several servers a caller can get more than one share.

## Limits to know
- Run history lives on the server's own disk. It is gone when the server stops (Vercel stops it after about five minutes without visitors)
  and a replay or follow-up can fail if another server answers. A shared Postgres (`FINAGENT_PG_DSN`) would remove both limits.
- The first visit after a quiet period waits for the server to start.
- Container images on Vercel are a beta feature (checked 2026-12-26).

## Run the same image yourself
`docker build -f Dockerfile.vercel -t finagent-demo . && docker run --rm -p 8080:80 finagent-demo`, then open http://localhost:8080.

## Tested
2026-12-26, this image with 1 CPU, 2 GB and `VERCEL=1`, on a build machine: first page and complete alert list 1.9 seconds after start,
answers in 0.1 to 0.3 seconds, 149 MB of memory, the eleventh request to change or ask something in a minute refused, and no start with a
key or another mode. The same day it was deployed on Vercel at
https://payment-agents-five.vercel.app and checked in a browser: every page loaded and the guided investigation gave the right answer.
Replay sometimes failed there, for the reason under Limits.
