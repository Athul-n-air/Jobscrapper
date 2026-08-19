"""
Shared ingestion primitives: pacing, identity rotation, retry/backoff, and a
per-source circuit breaker. Every SourceClient (RemoteOK, WWR RSS, ...) is
built on top of these instead of firing raw HTTP calls, so the anti-detection
and resilience behavior lives in one place and is testable in isolation.
"""
from __future__ import annotations

import abc
import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import httpx

from app import config
from app.findings import Report, Severity

logger = logging.getLogger("ingestion")


# --------------------------------------------------------------------------
# Pacing: no two requests to the same source ever fire back-to-back. The
# delay is randomized within a band, not fixed, because a fixed interval is
# itself a fingerprint (see DESIGN.md "Detection surface").
# --------------------------------------------------------------------------
class RateLimiter:
    def __init__(self, min_interval: float = config.MIN_REQUEST_INTERVAL,
                 max_interval: float = config.MAX_REQUEST_INTERVAL) -> None:
        self.min_interval = min_interval
        self.max_interval = max_interval
        self._last_request_at: float | None = None
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            if self._last_request_at is not None:
                elapsed = now - self._last_request_at
                wait_for = random.uniform(self.min_interval, self.max_interval) - elapsed
                if wait_for > 0:
                    await asyncio.sleep(wait_for)
            self._last_request_at = time.monotonic()


# --------------------------------------------------------------------------
# Circuit breaker: CLOSED (normal) -> OPEN (tripped, short-circuit calls)
# -> HALF_OPEN (cooldown elapsed, allow exactly one trial call) -> CLOSED
# or back to OPEN depending on the trial's outcome.
# --------------------------------------------------------------------------
class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class CircuitBreaker:
    failure_threshold: int = config.CIRCUIT_FAILURE_THRESHOLD
    cooldown_seconds: float = config.CIRCUIT_COOLDOWN_SECONDS
    state: CircuitState = CircuitState.CLOSED
    consecutive_failures: int = 0
    opened_at: float | None = None

    def allow_request(self) -> bool:
        if self.state == CircuitState.CLOSED:
            return True
        if self.state == CircuitState.OPEN:
            assert self.opened_at is not None
            if time.monotonic() - self.opened_at >= self.cooldown_seconds:
                self.state = CircuitState.HALF_OPEN
                return True
            return False
        # HALF_OPEN: allow the single trial request through.
        return True

    def record_success(self) -> None:
        self.state = CircuitState.CLOSED
        self.consecutive_failures = 0
        self.opened_at = None

    def record_failure(self) -> None:
        self.consecutive_failures += 1
        if self.state == CircuitState.HALF_OPEN or self.consecutive_failures >= self.failure_threshold:
            self.state = CircuitState.OPEN
            self.opened_at = time.monotonic()

    def status(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "consecutive_failures": self.consecutive_failures,
            "cooldown_remaining": (
                max(0.0, self.cooldown_seconds - (time.monotonic() - self.opened_at))
                if self.state == CircuitState.OPEN and self.opened_at is not None
                else 0.0
            ),
        }


# --------------------------------------------------------------------------
# Identity: rotate UA + Accept-Language per request. A single httpx.AsyncClient
# per source still reuses the TCP connection / cookie jar within a run (real
# browsers don't open a fresh socket per request either), but the visible
# header fingerprint varies.
# --------------------------------------------------------------------------
def build_headers() -> dict[str, str]:
    return {
        "User-Agent": random.choice(config.USER_AGENTS),
        "Accept-Language": random.choice(config.ACCEPT_LANGUAGES),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Encoding": "gzip, deflate, br",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
    }


class RetryableError(Exception):
    """Raised for failures worth retrying: timeouts, 429, 5xx."""


async def fetch_with_retry(
    client: httpx.AsyncClient,
    url: str,
    report: Report,
    source_name: str,
    *,
    max_retries: int = config.MAX_RETRIES,
    backoff_base: float = config.BACKOFF_BASE_SECONDS,
    **kwargs: Any,
) -> httpx.Response:
    """GET url, retrying retryable failures with exponential backoff + jitter.

    Raises the last error if every attempt fails so the caller's circuit
    breaker can record it.
    """
    last_exc: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            response = await client.get(url, headers=build_headers(), timeout=config.REQUEST_TIMEOUT_SECONDS, **kwargs)
            if response.status_code == 429 or response.status_code >= 500:
                raise RetryableError(f"HTTP {response.status_code}")
            response.raise_for_status()
            return response
        except (httpx.TimeoutException, httpx.TransportError, RetryableError) as exc:
            last_exc = exc
            report.add(
                Severity.WARN if attempt < max_retries else Severity.ERROR,
                code="request_retry" if attempt < max_retries else "request_failed",
                message=f"attempt {attempt}/{max_retries} failed: {exc}",
                source=source_name,
                url=url,
            )
            if attempt < max_retries:
                delay = backoff_base * (2 ** (attempt - 1)) + random.uniform(0, 1)
                await asyncio.sleep(delay)
    assert last_exc is not None
    raise last_exc


class SourceClient(abc.ABC):
    """Base for a single job-listing source. Subclasses implement fetch_raw()
    (network I/O, retried/paced/breaker-protected by the base) and
    parse() (raw payload -> list[JobListing], tolerant of missing/renamed
    fields — see DESIGN.md "Resilience")."""

    name: str

    def __init__(self) -> None:
        self.rate_limiter = RateLimiter()
        self.circuit = CircuitBreaker()

    @abc.abstractmethod
    async def fetch_raw(self, client: httpx.AsyncClient, report: Report) -> Any:
        ...

    @abc.abstractmethod
    def parse(self, raw: Any, report: Report) -> list[Any]:
        ...

    async def run(self, client: httpx.AsyncClient, report: Report) -> list[Any]:
        report.sources_attempted.append(self.name)
        if not self.circuit.allow_request():
            report.add(
                Severity.WARN,
                code="circuit_open",
                message=f"{self.name} circuit is OPEN, skipping this cycle",
                source=self.name,
                **self.circuit.status(),
            )
            return []

        await self.rate_limiter.acquire()
        try:
            raw = await self.fetch_raw(client, report)
        except Exception as exc:  # noqa: BLE001 - deliberately broad: any network failure trips the breaker
            self.circuit.record_failure()
            report.add(
                Severity.ERROR,
                code="source_unreachable",
                message=f"{self.name} fetch failed after retries: {exc}",
                source=self.name,
            )
            return []

        self.circuit.record_success()
        try:
            listings = self.parse(raw, report)
        except Exception as exc:  # noqa: BLE001 - a parse-level crash must not kill the run
            report.add(
                Severity.CRITICAL,
                code="parse_crashed",
                message=f"{self.name} parser raised unexpectedly: {exc}",
                source=self.name,
            )
            return []

        if listings:
            report.sources_succeeded.append(self.name)
        else:
            report.add(
                Severity.WARN,
                code="empty_response",
                message=f"{self.name} returned zero parseable listings",
                source=self.name,
            )
        return listings
