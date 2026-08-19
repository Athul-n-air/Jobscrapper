# Acdyon Job Scraper — Part 1

A resilient, multi-source job listing ingestion pipeline with a live dashboard. Built for the Acdyon Technologies Frontend Challenge, Part 1.

See [DESIGN.md](DESIGN.md) for the detection-surface / ingestion-strategy / resilience / stopping-line write-up, and [DECISIONS.md](DECISIONS.md) for the 1-page summary.

## What it does

- Pulls real job listings from two independent public sources every 15 minutes: [RemoteOK's public API](https://remoteok.com/api) and [We Work Remotely's public RSS feed](https://weworkremotely.com/remote-jobs.rss).
- Each source runs behind its own rate limiter, circuit breaker, and retry/backoff — see `app/ingestion/base.py`.
- Every anomaly (retry, skipped record, tripped circuit, repaired bad data) is captured as a structured `Finding` and surfaced live on the dashboard, not swallowed.
- Optional: a local Ollama agent ranks ingested jobs against a free-text role profile you type into the dashboard. Gracefully reports itself unavailable if no local Ollama instance is reachable (e.g. on the deployed instance).

## Run it locally

Requires Python 3.11+ (developed against 3.14; a 3.12 pin is used for deploy since it has broader prebuilt-wheel availability).

```bash
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8420
```

Open `http://127.0.0.1:8420`.

Optional — for the job-matching feature, run [Ollama](https://ollama.com) locally with a model pulled (defaults to `llama3.2:latest`; override with the `OLLAMA_MODEL` env var).

## Run the tests

```bash
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest -v
```

28 tests covering rate limiting, circuit breaker state transitions, resilient parsing (malformed/missing fields on both sources), pipeline failover, and the AI matching layer's response normalization.

## Deploy

Configured for [Render](https://render.com) via `render.yaml` (free web service, Procfile-based). Push to a GitHub repo, connect it in the Render dashboard, and it builds/deploys automatically. The Ollama matching feature will report itself unavailable on Render (no local LLM there) — the scraper itself is unaffected, per the graceful-degradation design in `DESIGN.md`.

## Known limitations (by design, for a demo of this scope)

- SQLite storage on Render's free tier is ephemeral — data resets on redeploy. Fine for a live demo; a production version would use a managed Postgres instance.
- No TLS/JA3 fingerprint matching or proxy rotation — not needed against the current low-risk sources, called out explicitly in `DESIGN.md` as required extensions for a harder target.
