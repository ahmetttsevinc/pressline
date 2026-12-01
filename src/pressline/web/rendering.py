"""Template environment, page/fragment rendering and the flash mechanism of the HTML UI.

One ``Jinja2Templates`` instance serves every page. Templates get, besides
their own context:

- ``user`` (the logged-in ``User`` or ``None``) and ``nav`` (the navigation
  entries this user may open; the routes enforce the same rules),
- ``csrf_token`` (embedded in every form and in the ``hx-headers`` of ``<body>``),
- ``settings`` (version, git sha, repository URL, demo mode),
- ``flashes()``: pops the one-shot notices stored by ``flash`` (only the
  layout calls it, so fragments never swallow a notice),
- the filters ``dt`` (timestamp in the display time zone with UTC on hover)
  and ``num`` (fixed decimals with tabular figures, "n/a" for ``None``).

HTMX requests (``HX-Request: true``) get fragments; ``page_or_fragment``
renders the fragment for them and the complete page otherwise, so every
endpoint also works without JavaScript.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Final
from zoneinfo import ZoneInfo

import jinja2
from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse
from markupsafe import Markup, escape
from starlette.templating import Jinja2Templates

from pressline.api.security import csrf_token
from pressline.api.state import get_state
from pressline.domain.models import Role, User
from pressline.web.presenters import GRADE_LABELS, grade

TEMPLATE_DIR: Final = Path(__file__).parent / "templates"
STATIC_DIR: Final = Path(__file__).parent / "static"
HX_REQUEST_HEADER: Final = "HX-Request"
_FLASH_KEY: Final = "flash"
MAX_FLASHES: Final = 5


class FlashLevel(StrEnum):
    """Visual weight of a one-shot notice."""

    SUCCESS = "success"
    INFO = "info"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class NavItem:
    """An entry of the top navigation."""

    label: str
    href: str
    testid: str
    roles: frozenset[Role] | None = None
    """``None``: every logged-in user."""


NAVIGATION: Final = (
    NavItem("Dashboard", "/", "nav-dashboard"),
    NavItem("Batches", "/batches", "nav-batches"),
    NavItem("Products", "/products", "nav-products"),
    NavItem("Audit trail", "/audit", "nav-audit", frozenset({Role.QA, Role.ADMIN})),
    NavItem("Admin", "/admin", "nav-admin", frozenset({Role.ADMIN})),
)


def navigation_for(user: User | None) -> tuple[NavItem, ...]:
    """The navigation entries ``user`` may open (none when logged out)."""
    if user is None:
        return ()
    return tuple(item for item in NAVIGATION if item.roles is None or user.role in item.roles)


def is_htmx(request: Request) -> bool:
    """Whether the request was made by HTMX (and expects a fragment)."""
    return request.headers.get(HX_REQUEST_HEADER) == "true"


def flash(request: Request, message: str, level: FlashLevel = FlashLevel.SUCCESS) -> None:
    """Store a notice that the next full page render shows once."""
    pending = list(request.session.get(_FLASH_KEY, []))[-(MAX_FLASHES - 1) :]
    pending.append({"level": level.value, "message": message})
    request.session[_FLASH_KEY] = pending


def _pop_flashes(request: Request) -> list[dict[str, str]]:
    pending = request.session.pop(_FLASH_KEY, [])
    return [entry for entry in pending if isinstance(entry, dict)]


def format_timestamp(value: datetime | None, timezone: str, *, with_seconds: bool = True) -> Markup:
    """``<time>`` in ``timezone`` with the UTC value in ``datetime`` and ``title``."""
    if value is None:
        return Markup('<span class="muted">-</span>')
    utc = value.astimezone(UTC)
    local = utc.astimezone(ZoneInfo(timezone))
    shown = local.strftime("%Y-%m-%d %H:%M:%S" if with_seconds else "%Y-%m-%d %H:%M")
    iso = utc.isoformat(timespec="seconds").replace("+00:00", "Z")
    title = utc.strftime("%Y-%m-%d %H:%M:%S UTC")
    return Markup(  # noqa: S704 - every interpolated value is escaped
        f'<time datetime="{escape(iso)}" title="{escape(title)}">'
        f'{escape(shown)} <span class="tz">{escape(local.tzname() or "")}</span></time>'
    )


def format_number(value: float | int | None, decimals: int = 2, *, signed: bool = False) -> str:
    """Fixed decimals (``"n/a"`` for ``None``); ``signed`` adds an explicit ``+``."""
    if value is None:
        return "n/a"
    if round(value, decimals) == 0:
        value = 0.0  # no "-0.00"
    return f"{value:+.{decimals}f}" if signed else f"{value:.{decimals}f}"


def sentence(text: str) -> str:
    """Domain error messages are lower-case clauses; show them as a sentence."""
    text = text.strip()
    if not text:
        return text
    return text[0].upper() + text[1:] + ("" if text.endswith(".") else ".")


def format_grouped(value: int) -> str:
    """An integer with thin spaces between groups of three digits (SI style)."""
    return f"{value:,}".replace(",", "\u2009")


def _environment() -> jinja2.Environment:
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(TEMPLATE_DIR),
        autoescape=jinja2.select_autoescape(default=True, default_for_string=True),
        undefined=jinja2.StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["num"] = format_number
    env.filters["sentence"] = sentence
    env.filters["grouped"] = format_grouped
    env.globals["utc"] = UTC
    env.globals["grade"] = grade
    env.globals["grade_label"] = GRADE_LABELS.__getitem__
    return env


def _base_context(request: Request) -> dict[str, Any]:
    settings = get_state(request).settings
    timezone = settings.web.display_timezone

    def dt(value: datetime | None, with_seconds: bool = True) -> Markup:
        return format_timestamp(value, timezone, with_seconds=with_seconds)

    return {
        "settings": settings,
        "csrf_token": csrf_token(request),
        "flashes": lambda: _pop_flashes(request),
        "dt": dt,
        "static_version": f"{settings.version}-{settings.git_sha}",
    }


templates: Final = Jinja2Templates(env=_environment(), context_processors=[_base_context])


def render(
    request: Request,
    name: str,
    *,
    user: User | None,
    status_code: int = 200,
    headers: Mapping[str, str] | None = None,
    **context: Any,
) -> HTMLResponse:
    """Render template ``name`` for ``user``."""
    response: HTMLResponse = templates.TemplateResponse(
        request,
        name,
        {"user": user, "nav": navigation_for(user), **context},
        status_code=int(status_code),
        headers=headers,
    )
    return response


def page_or_fragment(
    request: Request,
    *,
    page: str,
    fragment: str,
    user: User | None,
    status_code: int = 200,
    headers: Mapping[str, str] | None = None,
    **context: Any,
) -> HTMLResponse:
    """The fragment for HTMX, the complete page (which includes the fragment) otherwise."""
    name = fragment if is_htmx(request) else page
    return render(request, name, user=user, status_code=status_code, headers=headers, **context)


def see_other(url: str) -> RedirectResponse:
    """``303 See Other``: the redirect of Post/Redirect/Get."""
    return RedirectResponse(url, status_code=303)


def safe_next(target: str | None, default: str = "/") -> str:
    """A same-site path to continue at after login; anything else becomes ``default``."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return default
    return target
