"""In-memory token bucket rate limiting per client IP (PRD 18.6, ADR 0013).

Each ``(bucket name, client ip)`` pair has a bucket holding up to
``per_minute`` tokens that refills continuously at ``per_minute / 60`` tokens
per second. A request takes one token; with none left it is answered with
``429`` and a ``Retry-After`` header saying when the next token arrives.

Limitation: the buckets live in this process's memory. They are lost on
restart and not shared between processes, so the web service must run as a
single uvicorn worker for the limits to mean what they say. That is enough
for one demo host behind Cloudflare; scaling out would need a shared store.

The clock is injectable (``time.monotonic`` by default) so tests can move
time instead of sleeping.
"""

from __future__ import annotations

import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from http import HTTPStatus
from typing import Final

from fastapi import Request

from pressline.api.problems import ApiError
from pressline.api.security import client_ip
from pressline.api.state import get_state
from pressline.config import RateLimitSettings

MonotonicClock = Callable[[], float]
DEFAULT_MAX_TRACKED_CLIENTS: Final = 10_000


class RateLimit(StrEnum):
    """The rate-limited actions and their configuration names."""

    LOGIN = "login"
    DEMO_FAULTS = "demo_faults"
    CSV_UPLOAD = "csv_upload"
    SIGNATURES = "signatures"


class RateLimitedError(ApiError):
    """The client used up its tokens for this action."""

    status = HTTPStatus.TOO_MANY_REQUESTS
    title = "Too Many Requests"
    slug = "rate-limited"


@dataclass(slots=True)
class _Bucket:
    tokens: float
    updated: float


class TokenBucketLimiter:
    """Token buckets keyed by ``(RateLimit, client)``; see the module docstring."""

    def __init__(
        self,
        settings: RateLimitSettings,
        *,
        clock: MonotonicClock = time.monotonic,
        max_tracked_clients: int = DEFAULT_MAX_TRACKED_CLIENTS,
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._max_tracked = max_tracked_clients
        self._buckets: dict[tuple[RateLimit, str], _Bucket] = {}

    @property
    def enabled(self) -> bool:
        """Whether limits are enforced at all (``web.rate_limits.enabled``)."""
        return self._settings.enabled

    def per_minute(self, limit: RateLimit) -> int:
        """The configured number of requests per minute for ``limit``."""
        per_minute: int = getattr(self._settings, f"{limit.value}_per_minute")
        return per_minute

    def hit(self, limit: RateLimit, client: str) -> None:
        """Take one token for ``client`` or raise ``RateLimitedError`` with ``Retry-After``."""
        if not self.enabled:
            return
        capacity = float(self.per_minute(limit))
        rate = capacity / 60.0
        now = self._clock()
        bucket = self._buckets.get((limit, client))
        if bucket is None:
            self._make_room(now)
            bucket = self._buckets[(limit, client)] = _Bucket(tokens=capacity, updated=now)
        else:
            bucket.tokens = min(capacity, bucket.tokens + (now - bucket.updated) * rate)
            bucket.updated = now
        if bucket.tokens >= 1.0:
            bucket.tokens -= 1.0
            return
        retry_after = max(1, math.ceil((1.0 - bucket.tokens) / rate)) if rate > 0 else 60
        raise RateLimitedError(
            f"too many {limit.value.replace('_', ' ')} requests; "
            f"the limit is {int(capacity)} per minute, retry in {retry_after} s",
            headers={"Retry-After": str(retry_after)},
        )

    def _make_room(self, now: float) -> None:
        """Bound memory: forget buckets that have refilled, then the least recently used."""
        if len(self._buckets) < self._max_tracked:
            return
        for key, bucket in list(self._buckets.items()):
            capacity = float(self.per_minute(key[0]))
            if bucket.tokens + (now - bucket.updated) * capacity / 60.0 >= capacity:
                del self._buckets[key]
        while len(self._buckets) >= self._max_tracked:
            oldest = min(self._buckets, key=lambda key: self._buckets[key].updated)
            del self._buckets[oldest]


def rate_limit(limit: RateLimit) -> Callable[[Request], Awaitable[None]]:
    """Return a FastAPI dependency that takes one ``limit`` token for the client IP.

    Usage: ``dependencies=[Depends(rate_limit(RateLimit.LOGIN))]`` on a route.
    The dependency is ``async`` so it runs on the event loop thread: the
    limiter is not thread-safe and does not need to be.
    """

    async def take_token(request: Request) -> None:
        get_state(request).rate_limiter.hit(limit, client_ip(request))

    take_token.__name__ = f"rate_limit_{limit.value}"
    return take_token
