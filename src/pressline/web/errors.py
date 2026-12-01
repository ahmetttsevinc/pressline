"""HTML rendering of problems (``api.problems.set_problem_renderer``) for non-API paths.

- 401: full page requests are redirected to ``/login?next=<path>``; HTMX
  requests get ``HX-Redirect`` so the whole page goes to the login form.
- HTMX requests: a notice fragment swapped into the page's ``#notices``
  region (``HX-Retarget``), with the problem's status code.
- Everything else: the error page with title, detail and status.

Only browsers get HTML: requests that neither come from HTMX nor accept
``text/html`` (probes, scripts, ``curl``) keep the problem+json response.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Final
from urllib.parse import urlencode

from fastapi import Request
from fastapi.responses import Response

from pressline.api.problems import Problem
from pressline.api.security import session_user_id
from pressline.api.state import get_state
from pressline.domain.errors import AuthenticationError
from pressline.domain.models import User
from pressline.logging import get_logger
from pressline.web.rendering import is_htmx, render, safe_next, see_other

NOTICE_TARGET: Final = "#notices"

_log = get_logger(__name__)

_FRIENDLY_TITLES: Final = {
    HTTPStatus.FORBIDDEN: "Not permitted",
    HTTPStatus.NOT_FOUND: "Not found",
    HTTPStatus.CONFLICT: "Not possible right now",
    HTTPStatus.UNPROCESSABLE_ENTITY: "Please check your input",
    HTTPStatus.TOO_MANY_REQUESTS: "Slow down",
    HTTPStatus.REQUEST_ENTITY_TOO_LARGE: "Upload too large",
    HTTPStatus.SERVICE_UNAVAILABLE: "Temporarily unavailable",
}


def login_url(request: Request) -> str:
    """The login page, remembering the page the visitor wanted (for GET requests)."""
    if request.method != "GET":
        target = "/"
    else:
        target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return f"/login?{urlencode({'next': safe_next(target)})}"


async def _session_user(request: Request) -> User | None:
    """The logged-in user for the layout of the error page, if it can be determined."""
    user_id = session_user_id(request.session) if "session" in request.scope else None
    if user_id is None:
        return None
    try:
        return await get_state(request).services.auth.get_active_user(user_id)
    except AuthenticationError:
        return None
    except Exception:  # the error page must render even when the database is down
        _log.warning("error_page_user_lookup_failed", exc_info=True)
        return None


def wants_html(request: Request) -> bool:
    """Whether the client is a browser page or HTMX (content negotiation on ``Accept``)."""
    return is_htmx(request) or "text/html" in request.headers.get("accept", "")


async def render_problem_page(request: Request, problem: Problem) -> Response | None:
    """The ``ProblemRenderer`` of the HTML UI (see the module docstring)."""
    if not wants_html(request):
        return None
    if problem.status == HTTPStatus.UNAUTHORIZED:
        if is_htmx(request):
            # HTMX follows HX-Redirect with a full page load, whatever the status.
            return Response(status_code=HTTPStatus.UNAUTHORIZED, headers={"HX-Redirect": "/login"})
        return see_other(login_url(request))
    title = _FRIENDLY_TITLES.get(HTTPStatus(problem.status), problem.title)
    headers = dict(problem.headers)
    if is_htmx(request):
        headers |= {"HX-Retarget": NOTICE_TARGET, "HX-Reswap": "innerHTML"}
        return render(
            request,
            "partials/_problem_notice.html",
            user=None,
            status_code=problem.status,
            headers=headers,
            title=title,
            problem=problem,
        )
    return render(
        request,
        "error.html",
        user=await _session_user(request),
        status_code=problem.status,
        headers=headers,
        title=title,
        problem=problem,
    )
