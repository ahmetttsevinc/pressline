"""Client address resolution and the WebSocket Origin check."""

from __future__ import annotations

import pytest
from starlette.datastructures import Headers
from starlette.types import Scope

from pressline.api.security import client_ip_from_scope
from pressline.api.websocket import origin_allowed


def scope(peer: str | None, headers: dict[str, str] | None = None) -> Scope:
    return {
        "type": "http",
        "client": (peer, 50000) if peer is not None else None,
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
    }


def test_socket_peer_is_the_client_by_default() -> None:
    assert client_ip_from_scope(scope("198.51.100.4")) == "198.51.100.4"


def test_cloudflare_header_is_honoured_from_loopback_only() -> None:
    header = {"CF-Connecting-IP": "203.0.113.9"}

    assert client_ip_from_scope(scope("127.0.0.1", header)) == "203.0.113.9"
    assert client_ip_from_scope(scope("::1", header)) == "203.0.113.9"
    assert client_ip_from_scope(scope("198.51.100.4", header)) == "198.51.100.4"


@pytest.mark.parametrize("value", ["", "not-an-ip", "203.0.113.9, 10.0.0.1"])
def test_unusable_cloudflare_header_falls_back_to_the_peer(value: str) -> None:
    assert client_ip_from_scope(scope("127.0.0.1", {"CF-Connecting-IP": value})) == "127.0.0.1"


def test_missing_peer_is_none() -> None:
    assert client_ip_from_scope(scope(None)) is None


def handshake(origin: str | None, host: str = "pressline.local:8000") -> Headers:
    raw = {"host": host} | ({"origin": origin} if origin is not None else {})
    return Headers(raw)


@pytest.mark.parametrize(
    ("origin", "scheme", "allowed"),
    [
        ("http://pressline.local:8000", "ws", True),
        ("HTTP://Pressline.Local:8000", "ws", True),
        ("https://pressline.example", "wss", True),
        ("https://pressline.example:443", "ws", True),
        ("http://pressline.local:8000", "wss", False),
        ("https://evil.example", "wss", False),
        ("null", "ws", False),
        (None, "ws", False),
    ],
)
def test_origin_must_match_the_host_or_the_public_url(
    origin: str | None, scheme: str, allowed: bool
) -> None:
    result = origin_allowed(
        handshake(origin), scheme=scheme, public_url="https://pressline.example"
    )

    assert result is allowed
