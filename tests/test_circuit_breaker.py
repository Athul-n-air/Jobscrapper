from app.ingestion.base import CircuitBreaker, CircuitState


def test_starts_closed_and_allows_requests():
    cb = CircuitBreaker(failure_threshold=3, cooldown_seconds=60)
    assert cb.state == CircuitState.CLOSED
    assert cb.allow_request() is True


def test_opens_after_threshold_consecutive_failures():
    cb = CircuitBreaker(failure_threshold=3, cooldown_seconds=60)
    cb.record_failure()
    cb.record_failure()
    assert cb.state == CircuitState.CLOSED  # not yet at threshold
    cb.record_failure()
    assert cb.state == CircuitState.OPEN


def test_open_circuit_rejects_requests_before_cooldown():
    cb = CircuitBreaker(failure_threshold=1, cooldown_seconds=60)
    cb.record_failure()
    assert cb.state == CircuitState.OPEN
    assert cb.allow_request() is False


def test_open_circuit_allows_trial_after_cooldown():
    cb = CircuitBreaker(failure_threshold=1, cooldown_seconds=0.01)
    cb.record_failure()
    assert cb.allow_request() is False
    import time
    time.sleep(0.02)
    assert cb.allow_request() is True
    assert cb.state == CircuitState.HALF_OPEN


def test_success_in_half_open_closes_circuit():
    cb = CircuitBreaker(failure_threshold=1, cooldown_seconds=0.01)
    cb.record_failure()
    import time
    time.sleep(0.02)
    cb.allow_request()  # transitions to HALF_OPEN
    cb.record_success()
    assert cb.state == CircuitState.CLOSED
    assert cb.consecutive_failures == 0


def test_failure_in_half_open_reopens_circuit():
    cb = CircuitBreaker(failure_threshold=1, cooldown_seconds=0.01)
    cb.record_failure()
    import time
    time.sleep(0.02)
    cb.allow_request()  # transitions to HALF_OPEN
    cb.record_failure()
    assert cb.state == CircuitState.OPEN
