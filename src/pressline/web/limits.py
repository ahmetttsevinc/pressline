"""Rate limits whose rejection the page shows inline instead of as an error page.

``soft_rate_limit(limit)`` wraps ``api.ratelimit.rate_limit``: it takes a
token exactly like the API dependency, but instead of raising it hands the
handler a friendly message (or ``None``), so the login form, the signature
form, the CSV import and the demo panel can say "please wait" in place.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import Request

from pressline.api.ratelimit import RateLimit, RateLimitedError, rate_limit

RateLimitNotice = str | None
"""``None``: the request may proceed; otherwise the message to show."""


def soft_rate_limit(limit: RateLimit) -> Callable[[Request], Awaitable[RateLimitNotice]]:
    """Return a dependency that takes a ``limit`` token and reports a rejection as text."""
    take_token = rate_limit(limit)

    async def check(request: Request) -> RateLimitNotice:
        try:
            await take_token(request)
        except RateLimitedError as exc:
            retry_after = exc.headers.get("Retry-After", "a few")
            return (
                f"Too many requests in a short time. Please wait {retry_after} seconds "
                "and try again."
            )
        return None

    check.__name__ = f"soft_rate_limit_{limit.value}"
    return check
