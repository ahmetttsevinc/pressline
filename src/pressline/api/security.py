"""Browser sessions, CSRF protection and the client address.

Sessions
    Starlette's ``SessionMiddleware`` keeps the session in a cookie signed
    with ``itsdangerous`` (``PRESSLINE_SECRET_KEY``): ``HttpOnly``,
    ``SameSite=Lax``, ``Secure`` when ``web.session_cookie_secure`` is set, and
    expiring after ``web.session_max_age_seconds``. The session holds only the
    user id and the CSRF token; the user itself is re-loaded on every request
    (``deps.current_user``), so a deactivated account loses access at once.
    ``start_session`` empties the session before filling it, so no value of a
    pre-login session (in particular its CSRF token) survives the login.

    The cookie is the whole session: logging out deletes it in the browser,
    but a copy captured before the logout stays valid until it expires. That
    is the documented trade-off of stateless sessions (ADR 0013).

CSRF (synchroniser token)
    Every state-changing request authenticated by the session cookie must
    carry the session's token in the ``X-CSRF-Token`` header (HTMX, fetch) or
    in the form field ``csrf_token`` (plain HTML forms). ``deps.current_user``
    enforces this for every unsafe method, so no route can forget it.
    Exempt: ingest with ``X-API-Key`` (no cookie involved) and the login
    itself. Login CSRF (a foreign site logging the victim into an account of
    the attacker's choosing) is accepted for this demo: every account is a
    published demo account and nothing private can be planted or read.

Client address
    ``request.client.host`` is the socket peer as uvicorn reports it; in
    production uvicorn's ``--proxy-headers`` has already replaced it with the
    address from ``X-Forwarded-For`` of the trusted proxy. ``CF-Connecting-IP``
    is honoured on top of that only when the peer is a loopback address, i.e.
    ``cloudflared`` running on the same host (PRD 18.3).
"""

from __future__ import annotations

import hmac
import ipaddress
import secrets
from collections.abc import MutableMapping
from http import HTTPStatus
from typing import Any, Final

from fastapi import FastAPI, Request
from starlette.datastructures import Headers
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import HTTPConnection
from starlette.types import Scope

from pressline.api.problems import ApiError
from pressline.config import Settings
from pressline.domain.models import User

SESSION_COOKIE: Final = "pressline_session"
CSRF_HEADER: Final = "X-CSRF-Token"
CSRF_FORM_FIELD: Final = "csrf_token"
SAFE_METHODS: Final = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
CLOUDFLARE_CLIENT_IP_HEADER: Final = "CF-Connecting-IP"

_USER_ID_KEY: Final = "uid"
_CSRF_KEY: Final = "csrf"
_FORM_CONTENT_TYPES: Final = ("application/x-www-form-urlencoded", "multipart/form-data")


class CsrfError(ApiError):
    """A state-changing request lacks the session's CSRF token."""

    status = HTTPStatus.FORBIDDEN
    title = "CSRF token missing or invalid"
    slug = "csrf-failed"


def add_session_middleware(app: FastAPI, settings: Settings) -> None:
    """Install the signed cookie session with the flags described in the module docstring."""
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key,
        session_cookie=SESSION_COOKIE,
        max_age=settings.web.session_max_age_seconds,
        same_site="lax",
        https_only=settings.web.session_cookie_secure,
    )


def start_session(request: HTTPConnection, user: User) -> str:
    """Bind a fresh session to ``user`` and return its new CSRF token."""
    session = request.session
    session.clear()
    token = secrets.token_urlsafe(32)
    session[_USER_ID_KEY] = user.id
    session[_CSRF_KEY] = token
    return token


def end_session(request: HTTPConnection) -> None:
    """Forget everything in the session (the cookie is deleted with the response)."""
    request.session.clear()


def session_user_id(session: MutableMapping[str, Any]) -> int | None:
    """Return the user id stored in the session, if any."""
    user_id = session.get(_USER_ID_KEY)
    return user_id if isinstance(user_id, int) and not isinstance(user_id, bool) else None


def csrf_token(request: HTTPConnection) -> str:
    """Return the session's CSRF token, creating one if the session has none yet.

    Templates embed it in a hidden ``csrf_token`` field or an
    ``hx-headers='{"X-CSRF-Token": ...}'`` attribute.
    """
    token = request.session.get(_CSRF_KEY)
    if not isinstance(token, str) or not token:
        token = secrets.token_urlsafe(32)
        request.session[_CSRF_KEY] = token
    return token


async def verify_csrf(request: Request) -> None:
    """Raise ``CsrfError`` unless a state-changing request carries the session's token.

    The header is checked first; the form field only for form submissions,
    whose body FastAPI has already parsed (and cached) for the endpoint.
    """
    if request.method in SAFE_METHODS:
        return
    expected = request.session.get(_CSRF_KEY)
    supplied = request.headers.get(CSRF_HEADER)
    if supplied is None and _is_form(request):
        value = (await request.form()).get(CSRF_FORM_FIELD)
        supplied = value if isinstance(value, str) else None
    if not isinstance(expected, str) or not expected or not supplied:
        raise CsrfError(f"send the session's CSRF token in the {CSRF_HEADER} header")
    if not hmac.compare_digest(expected.encode(), supplied.encode()):
        raise CsrfError("the CSRF token does not match the session")


def _is_form(request: Request) -> bool:
    content_type = request.headers.get("content-type", "")
    return content_type.split(";", 1)[0].strip().lower() in _FORM_CONTENT_TYPES


def client_ip_from_scope(scope: Scope) -> str | None:
    """Return the client address of an HTTP or WebSocket scope (see module docstring)."""
    client = scope.get("client")
    peer: str | None = client[0] if client else None
    if peer is None or not _is_loopback(peer):
        return peer
    forwarded = Headers(scope=scope).get(CLOUDFLARE_CLIENT_IP_HEADER, "").strip()
    try:
        return str(ipaddress.ip_address(forwarded))
    except ValueError:
        return peer


def client_ip(request: HTTPConnection) -> str:
    """Return the client address used for rate limiting and audit entries."""
    return client_ip_from_scope(request.scope) or "unknown"


def _is_loopback(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False
