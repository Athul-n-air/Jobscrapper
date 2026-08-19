import time

import pytest

from app.ingestion.base import RateLimiter


async def test_second_acquire_waits_at_least_min_interval():
    limiter = RateLimiter(min_interval=0.2, max_interval=0.25)
    start = time.monotonic()
    await limiter.acquire()
    await limiter.acquire()
    elapsed = time.monotonic() - start
    assert elapsed >= 0.2


async def test_first_acquire_does_not_wait():
    limiter = RateLimiter(min_interval=5.0, max_interval=5.0)
    start = time.monotonic()
    await limiter.acquire()
    elapsed = time.monotonic() - start
    assert elapsed < 0.5
