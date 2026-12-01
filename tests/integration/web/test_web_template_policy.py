"""Static checks of the templates that keep the strict Content Security Policy workable.

The CSP is ``default-src 'self'; script-src 'self'`` without ``unsafe-inline``:
inline script code, inline event handlers, ``style`` attributes and ``<style>``
elements would be blocked by the browser, and external hosts are not allowed
at all. Only ``<script type="application/json">`` configuration blocks and
``<script src="/static/...">`` are permitted.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from pressline.web.rendering import STATIC_DIR, TEMPLATE_DIR

TEMPLATES = sorted(path for path in TEMPLATE_DIR.rglob("*") if path.is_file())
SCRIPT_TAG = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.IGNORECASE | re.DOTALL)
EVENT_HANDLER = re.compile(r"\son[a-z]+\s*=", re.IGNORECASE)
STYLE_ATTRIBUTE = re.compile(r"\sstyle\s*=", re.IGNORECASE)
EXTERNAL_URL = re.compile(r"(?:https?:)?//[a-z0-9.-]+\.[a-z]{2,}", re.IGNORECASE)
JS_URL = re.compile(r"javascript:", re.IGNORECASE)


def _ids(paths: list[Path]) -> list[str]:
    return [str(path.relative_to(TEMPLATE_DIR)) for path in paths]


def test_templates_are_found() -> None:
    names = set(_ids(TEMPLATES))
    assert {"base.html", "dashboard.html", "batch_detail.html", "login.html"} <= names


@pytest.mark.parametrize("path", TEMPLATES, ids=_ids(TEMPLATES))
def test_template_has_no_inline_script_code(path: Path) -> None:
    for attributes, body in SCRIPT_TAG.findall(path.read_text(encoding="utf-8")):
        if 'type="application/json"' in attributes:
            continue
        assert re.search(r'\ssrc="/static/', attributes), f"script without local src: {attributes}"
        assert body.strip() == "", "a <script src> must not contain code"


@pytest.mark.parametrize("path", TEMPLATES, ids=_ids(TEMPLATES))
def test_template_has_no_inline_handlers_styles_or_external_urls(path: Path) -> None:
    source = path.read_text(encoding="utf-8")

    assert not EVENT_HANDLER.search(source), "inline event handler (on...=)"
    assert not STYLE_ATTRIBUTE.search(source), "style attribute"
    assert "<style" not in source.lower(), "<style> element"
    assert not EXTERNAL_URL.search(source), "reference to an external host"
    assert not JS_URL.search(source), "javascript: URL"
    assert "hx-on" not in source, "hx-on needs eval, which the CSP forbids"


def test_static_scripts_do_not_need_eval() -> None:
    for script in (STATIC_DIR / "js").glob("*.js"):
        source = script.read_text(encoding="utf-8")
        assert "eval(" not in source, script.name
        assert "new Function" not in source, script.name
        assert ".innerHTML" not in source, script.name
