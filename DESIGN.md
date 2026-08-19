# Design Document — Part 1: Ingestion

## Scope note (read this first)

The brief's intro frames the problem around LinkedIn, Indeed, Naukri, and Wellfound. Its own **Scope guardrail** then requires the live demo to hit "a public job-board RSS/API, or a sandbox you control — not a live LinkedIn account." Those aren't in tension: the guardrail is telling you where to point the *deployed* pipeline, not what problem to design for.

So this document is split accordingly:

- **What's actually running**: the deployed demo ingests from RemoteOK's public JSON API and We Work Remotely's public RSS feed — both explicitly designed for programmatic consumption, no ToS violation, no account to burn.
- **What the design targets**: every section below is written against the harder case (a platform that fingerprints, rate-limits, and CAPTCHA-walls you), because that's what's graded. Where the current implementation is a simplified stand-in for a harder-target technique, it's called out explicitly rather than left implied.

The architecture (circuit breaker, rate limiter, retry/backoff, pluggable `SourceClient`) is the same whether the source is RemoteOK or LinkedIn — only the client implementation and its stealth requirements change.

## Architecture

```mermaid
flowchart LR
    subgraph Sources
        A[RemoteOK API]
        B[WWR RSS]
    end

    subgraph SourceClient
        RL[RateLimiter<br/>jittered pacing]
        CB{Circuit<br/>breaker}
        RT[fetch_with_retry<br/>exp. backoff]
        PA[parse<br/>per-record try/except]
    end

    A --> RL
    B --> RL
    RL --> CB
    CB -- closed/half-open --> RT
    CB -- open --> SKIP[skip this cycle]
    RT --> PA
    PA --> REP[Report<br/>Findings]
    PA --> DB[(SQLite)]
    REP --> DASH[Dashboard /<br/>status API]
    DB --> DASH
```

Each source is an independent `SourceClient` with its own rate limiter and circuit breaker (`app/ingestion/base.py`). The pipeline (`app/pipeline.py`) runs every configured source every cycle — see "Ingestion strategy" for why that beats a strict primary/fallback branch. Every anomaly, not just hard failures, becomes a `Finding` on a `Report` (`app/findings.py`) rather than a swallowed exception or a bare boolean — the same "report, not pass/fail" pattern used elsewhere in my scraping/rendering work, because a boolean can't tell you *what kind* of degraded state you're in.

## 1. Detection surface

What actually gives an automated client away, and what this design does about each:

| Signal | What it looks like | Addressed here | Addressed for a harder target |
|---|---|---|---|
| Missing/inconsistent headers | No `Accept-Language`, `Accept-Encoding` that doesn't match what the client can actually decode | Yes — `build_headers()` rotates UA + Accept-Language per request | Same, plus match the *order* and casing real browsers send (Chrome's header order is a known fingerprint) |
| Fixed request cadence | Requests land exactly N seconds apart — a cron tell | Yes — `RateLimiter` sleeps a random duration in a band, not a constant | Same primitive, tighter bands tuned per-source |
| TLS/JA3 fingerprint | `requests`/`httpx`'s TLS handshake doesn't match a real browser's cipher suite order | **Not addressed** — httpx's default TLS stack is fingerprintable | Would need `curl_cffi` or `tls-client` to impersonate a real Chrome TLS fingerprint |
| Headless browser fingerprint | `navigator.webdriver`, missing plugins, canvas/WebGL entropy, no real GPU | **Not applicable to current sources** (plain HTTP, no JS rendering) | For a JS-rendered target (LinkedIn), would need Playwright + a stealth patch set, real viewport/timezone/locale consistency, and accept it's an arms race against fingerprint providers like DataDome/PerimeterX |
| Behavioral patterns | No mouse movement, no scroll, instant form fills, requests firing faster than a human could read a page | Partially — jittered pacing approximates read-time delay | Real browser automation would need randomized scroll/hover/dwell, not just request-level jitter |
| IP-based rate limiting | Same IP hammering the same host from a single origin | Not needed here (RemoteOK's own API rate limits are generous) | Would need a rotating residential/mobile proxy pool — see Ingestion strategy |
| Encoding capability mismatch | Client claims `Accept-Encoding: br` but can't decode Brotli | **Found live while building this** — see below | Same fix generalizes: never advertise a capability you can't back |

That last row isn't hypothetical — it's a bug I hit and fixed while building this. My `build_headers()` advertised `Accept-Encoding: gzip, deflate, br`, but the `brotli` decoder package wasn't installed. RemoteOK served a Brotli-compressed response, httpx couldn't decode it, and the fetch failed with a UTF-8 decode error, which tripped the circuit breaker on the very first run. The fix wasn't to stop claiming Brotli support — a real Chrome does support it — it was to install the actual decoder so the claim is honest. A header that advertises a capability the client can't back is itself a fingerprint mismatch, which is exactly the class of tell this section is about.

### Observed, not assumed: what the four named platforms actually do

Everything above generalizes from documented anti-bot techniques. To ground it in something real, I ran a single, unauthenticated, non-repeated GET against each of the four platforms named in the brief's intro — one request per site, realistic browser headers, no login, no retry, no attempt to defeat whatever came back. This is diagnostic only and stops at observation; it is not part of the ingestion pipeline and nothing from it is scraped, stored, or reused — the scope guardrail's line (no live LinkedIn-class ingestion) still holds. The point was to replace "sites like this probably do X" with an actual answer.

| Site | HTTP | What's actually in the response |
|---|---|---|
| **LinkedIn** | 200 | Page title claims "1,000+ Software Engineer jobs," but the HTML contains **zero** real job cards (`job-search-card__title` count: 0). reCAPTCHA v3 loads passively, scoring the request invisibly in the background. A soft wall: you get a convincing-looking page, no data. |
| **Indeed** | 200 | Real data **is** server-rendered — 117 `jobTitle` and 27 `companyName` occurrences. But Cloudflare bot-management tokens (`cf_ts_tst`) and invisible reCAPTCHA v3 scoring are embedded in the same response. |
| **Naukri** | 200 | Pure Next.js app shell, zero server-rendered content, no explicit block either — there's simply nothing to parse without executing JavaScript first. |
| **Wellfound** | 200 | Also Next.js, but exposes a `__NEXT_DATA__` script tag — the framework's SSR hydration payload, sitting inline in the HTML. |

Four "similar" platforms, four different postures — and each implies a different, specific engineering response, not one generic "add stealth" answer:

- **LinkedIn's soft wall** means header/UA realism alone is worthless here — the gate isn't detection, it's that anonymous requests are architecturally never given real data. Getting past this requires an authenticated session, which immediately makes it an account-management problem (session pooling, per-account rate caps, ban-before-it-bans-you retirement), not a request-crafting one.
- **Indeed's invisible scoring** is the case this project's architecture is actually built for: the first request slips through with real data, and what determines whether the tenth request also does is exactly the rate limiter, jitter, and circuit-breaker design in this codebase — cadence and pattern, not any single request's headers.
- **Naukri's JS-only shell** means the entire `httpx`-based approach in this project is the wrong tool categorically, independent of stealth — nothing short of a real rendering engine (Playwright) gets you past the first byte, and that opens the separate headless-fingerprint problem in the table above.
- **Wellfound's leaky `__NEXT_DATA__`** is the outlier worth flagging on its own: some SSR frameworks hand you structured JSON for free, no rendering or fingerprint-matching required, just a script tag to parse. Worth checking for on any Next.js/Nuxt-style target before reaching for a browser at all — it's the cheapest possible win when it's there.

## 2. Ingestion strategy

**Rotation & pacing.** Per-request User-Agent and Accept-Language rotation (`config.USER_AGENTS`), jittered inter-request delay via `RateLimiter` (`MIN_REQUEST_INTERVAL`–`MAX_REQUEST_INTERVAL`, default 1.5–4s). A real `httpx.AsyncClient` is reused for the duration of a run rather than opening a fresh connection per request — real browsers keep connections alive too, and a client that never reuses a socket is its own tell.

**Session/identity management.** Each source gets its own client/session scope; nothing is shared across sources, so one source's request pattern can't leak into another's. For a login-gated target, this is where per-account session cookies and per-account request budgets would live — one identity, capped usage, retired before it looks anomalous, not shared across concurrent runs.

**Multi-source, not primary/fallback.** The pipeline runs RemoteOK and WWR *every* cycle, each behind its own circuit breaker, rather than "try A, fall back to B only when A is already down." With two independent sources, that's strictly more resilient: a tripped circuit on one source just means fewer jobs that cycle, not a failover branch that's only ever exercised once in production and is untested when it matters. I verified this is real, not aspirational, by deliberately breaking one source's parser mid-development (see Resilience) and confirming the other kept the pipeline producing data.

**Plan B when a source starts blocking mid-run.** Three layers, cheapest first:
1. Retry with exponential backoff + jitter (`fetch_with_retry`) absorbs transient 5xx/429/timeouts — most "blocking" is temporary rate-limiting, not a permanent ban.
2. If retries exhaust, the circuit breaker opens for a cooldown window (`CIRCUIT_COOLDOWN_SECONDS`, default 5 min) so the pipeline stops hammering a source that's actively rejecting it — continuing to retry a source that just CAPTCHA-walled you is how an IP goes from rate-limited to permanently banned.
3. The other source(s) keep running unaffected, so the dashboard degrades gracefully (fewer new jobs) instead of going dark.

For a harder target specifically, the same three layers would sit underneath: a rotating proxy pool (so "the source is blocking us" means rotating egress IP, not just backing off), a pool of authenticated sessions with per-session usage caps well under the platform's ban threshold, and the same circuit-breaker-per-identity pattern applied at the account level, not just the source level.

## 3. Resilience

The pipeline never lets one bad thing kill the whole run. Concretely:

- **Field-level tolerance.** `JobListing` (`app/models.py`) only requires `source`, `title`, `company`, `url`. Everything else — location, tags, salary, posted date — is optional. If a source renames or drops a field overnight, that field goes to `None` for the affected records; it doesn't take down the batch.
- **Record-level tolerance.** Every per-item parse is wrapped in its own try/except (`remoteok.py`, `wwr_rss.py`). One malformed listing produces a `WARN` finding and gets skipped; the other 199 still make it through.
- **Source-level tolerance.** If a source's fetch or parse crashes entirely, `SourceClient.run()` catches it, records the failure on that source's circuit breaker, and returns an empty list rather than propagating — the pipeline moves on to the next source.
- **Structured reporting, not silent failure.** Every anomaly — a retry, a skipped record, an open circuit, an empty response — becomes a `Finding` with a severity, not a swallowed exception. The dashboard's "Last ingestion run" panel surfaces these directly, so a degraded run is *visible*, not silently green.

This isn't just described — I hit three unrelated real failures while building this and the design held up each time:

1. **A hard dependency mismatch** (Brotli claimed but not installed, above) tripped the RemoteOK circuit breaker on the very first live run. The pipeline didn't crash — it logged `source_unreachable`, WWR kept ingesting, and the dashboard showed a degraded-but-alive state. Root cause fixed once identified.
2. **Corrupted upstream data.** RemoteOK's own API serves double-encoded UTF-8 for some non-Latin company/location names (confirmed by pulling the raw bytes directly — not something we introduced). Rather than either crashing on it or silently passing garbage through, the RemoteOK client now runs `ftfy.fix_text()` on the affected fields and logs an `INFO`-level `encoding_repaired` finding with a count, so the repair is visible instead of invisible.
3. **An LLM that didn't follow its own output contract.** The optional Ollama matching feature (see below) asked the model for a JSON array; on a single strong match it returned a bare JSON object instead, and separately returned a below-threshold match because the model didn't reliably self-enforce the "only score ≥40" instruction. Both are now handled in code — normalizing the object-vs-array shape and enforcing the score threshold server-side — because trusting a model's adherence to a prompt instruction as if it were a schema guarantee is the same mistake as trusting a source's markup not to change.

## 4. Where I'd stop

**What this pipeline will do:** hit sources that either provide a public API intended for programmatic use (RemoteOK, with attribution per their terms) or a public syndication feed built for consumption (WWR's RSS). Both are explicitly fine to poll.

**What it won't do, even if asked:** log into a real account to scrape an authenticated feed, solve or bypass a CAPTCHA, spoof a TLS/browser fingerprint to impersonate a human on a platform that has explicitly prohibited automated access in its ToS, or route traffic through a residential proxy pool to launder detected-and-blocked requests back into "undetected." The Part 1 brief itself draws this line via the scope guardrail; I'd draw it in the same place even without being told, because the technical capability to do those things doesn't change whether doing them without authorization is a ToS violation and, on some platforms, a CFAA-adjacent legal question I'm not going to answer by just shipping code.

**The line in practice:** if the business need is real (e.g. actually needing LinkedIn job data), the right next step is LinkedIn's Talent Solutions API or a licensed data partner (e.g. a provider that already has a data-sharing agreement), not unauthorized scraping at production scale. Where no legitimate path exists and the data is genuinely public-facing (visible to a logged-out visitor), the technical design above is the ceiling I'd operate under — rate-limited, identity-capped, backing off the moment a source signals it doesn't want the traffic — not an excuse to escalate stealth until it works anyway.
