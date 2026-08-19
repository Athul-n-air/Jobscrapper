# DECISIONS.md

**1. Why this ingestion strategy over the obvious alternative you rejected?**

The obvious alternative was "try primary source, fall back to secondary only on failure." I rejected it for a strict-failover design in favor of running both sources (RemoteOK API, WWR RSS) every cycle, each behind its own independent circuit breaker. A failover branch that only ever fires when production is already on fire is untested when it matters most. Running both concurrently means a degraded source just means fewer new jobs that cycle, not a code path nobody's exercised. I verified this directly by breaking one source mid-development (a Brotli-decoding bug tripped RemoteOK's circuit on the first live run) and confirming WWR kept the pipeline producing data the whole time — the "fallback" wasn't theoretical, it happened by accident before I'd even finished building, and the design held.

**2. One trade-off you made under the time limit, and what you'd do with a real week.**

I didn't implement TLS/JA3 fingerprint matching (e.g. via `curl_cffi`) or a proxy rotation pool — both called out explicitly as gaps in `DESIGN.md`'s detection-surface table. They're the two pieces that would actually matter for a JS-heavy, aggressively-fingerprinted target like LinkedIn, and both are too large to build and *verify* honestly in a few hours (proxy pools in particular are hard to test meaningfully without paying for residential IPs). With a real week: add `curl_cffi` for TLS impersonation, stand up a small rotating proxy pool with per-identity request budgets, and extend the circuit breaker to operate per-account rather than just per-source, so a single flagged identity gets retired without taking down the whole pipeline.

**3. Where did you use AI tools, and what did you personally verify or change afterward?**

I used Claude Code to scaffold the ingestion pipeline (rate limiter, circuit breaker, retry/backoff, `SourceClient` base) and the dashboard, and a local Ollama model (`llama3.2:latest`, called over raw HTTP — no SDK) for the optional job-matching feature. Nothing shipped un-inspected:

- Ran the pipeline live against real endpoints and caught three real bugs this way, not by reading the code: a Starlette API signature mismatch (`TemplateResponse` argument order changed in the installed version) causing a 500 on every page load; a Brotli-encoding mismatch that tripped the RemoteOK circuit breaker on the first run; and mojibake in non-Latin company/location names, which I traced to RemoteOK's own API serving corrupted double-encoded UTF-8 (confirmed by pulling the raw bytes directly, not assumed) — fixed with `ftfy`, not papered over.
- For the Ollama matching feature specifically: found by testing that `format="json"` guarantees valid JSON but not the array shape I asked for (a single match collapsed to a bare object), and that the model didn't reliably self-enforce the "score ≥ 40" instruction from the prompt. Both are now enforced in code rather than trusted as a contract the model would honor — the same lesson as trusting a source's markup not to change.
- Wrote all four `DESIGN.md` sections and this file myself, from the actual architecture and the actual bugs hit while building it — not generated from the prompt in isolation.
