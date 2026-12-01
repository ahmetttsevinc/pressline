"""Token bucket rate limiter with a hand-driven clock."""

from __future__ import annotations

import pytest

from pressline.api.ratelimit import RateLimit, RateLimitedError, TokenBucketLimiter
from pressline.config import RateLimitSettings


class FakeClock:
    def __init__(self) -> None:
        self.now = 500.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def limiter(clock: FakeClock) -> TokenBucketLimiter:
    return TokenBucketLimiter(RateLimitSettings(login_per_minute=10), clock=clock)


def exhaust(limiter: TokenBucketLimiter, limit: RateLimit, client: str, times: int) -> None:
    for _ in range(times):
        limiter.hit(limit, client)


def test_allows_the_configured_burst_then_rejects_with_retry_after(
    limiter: TokenBucketLimiter,
) -> None:
    exhaust(limiter, RateLimit.LOGIN, "198.51.100.1", 10)

    with pytest.raises(RateLimitedError) as rejected:
        limiter.hit(RateLimit.LOGIN, "198.51.100.1")

    problem = rejected.value.to_problem()
    assert problem.status == 429
    assert problem.headers == {"Retry-After": "6"}
    assert "10 per minute" in problem.detail


def test_tokens_refill_continuously(limiter: TokenBucketLimiter, clock: FakeClock) -> None:
    exhaust(limiter, RateLimit.LOGIN, "c", 10)

    clock.now += 5.9
    with pytest.raises(RateLimitedError) as rejected:
        limiter.hit(RateLimit.LOGIN, "c")
    clock.now += 0.1
    limiter.hit(RateLimit.LOGIN, "c")
    clock.now += 60
    exhaust(limiter, RateLimit.LOGIN, "c", 10)

    assert rejected.value.headers["Retry-After"] == "1"


def test_buckets_are_separate_per_client_and_per_action(limiter: TokenBucketLimiter) -> None:
    exhaust(limiter, RateLimit.LOGIN, "a", 10)

    limiter.hit(RateLimit.LOGIN, "b")
    limiter.hit(RateLimit.SIGNATURES, "a")


def test_each_action_uses_its_own_limit(limiter: TokenBucketLimiter) -> None:
    exhaust(limiter, RateLimit.CSV_UPLOAD, "a", 3)

    with pytest.raises(RateLimitedError):
        limiter.hit(RateLimit.CSV_UPLOAD, "a")
    assert limiter.per_minute(RateLimit.DEMO_FAULTS) == 6


def test_disabled_limiter_never_rejects(clock: FakeClock) -> None:
    limiter = TokenBucketLimiter(RateLimitSettings(enabled=False), clock=clock)

    exhaust(limiter, RateLimit.CSV_UPLOAD, "a", 100)


def test_memory_is_bounded_by_forgetting_idle_clients(clock: FakeClock) -> None:
    limiter = TokenBucketLimiter(RateLimitSettings(), clock=clock, max_tracked_clients=3)
    for client in ("a", "b", "c"):
        exhaust(limiter, RateLimit.LOGIN, client, 10)

    clock.now += 1
    limiter.hit(RateLimit.LOGIN, "d")  # evicts the least recently used bucket ("a")

    limiter.hit(RateLimit.LOGIN, "a")  # a fresh bucket again
    with pytest.raises(RateLimitedError):
        limiter.hit(RateLimit.LOGIN, "c")
