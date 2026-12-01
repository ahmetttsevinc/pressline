"""Unit tests of the audit hash chain, including the PostgreSQL round trip."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from pressline.audit import chain
from pressline.domain.errors import ValidationError
from pressline.domain.models import AuditEntry

T0 = datetime(2026, 3, 2, 8, 0, 0, 123456, tzinfo=UTC)


def make_chain(length: int) -> list[AuditEntry]:
    entries: list[AuditEntry] = []
    prev_hash = chain.GENESIS_HASH
    for offset in range(length):
        entry = chain.build_entry(
            entry_id=1 + offset,
            ts=T0 + timedelta(seconds=offset),
            actor_user_id=1,
            actor_label="operator",
            action="batch.start",
            entity_type="batch",
            entity_id=str(10 + offset),
            payload={"state": {"before": "PLANNED", "after": "RUNNING"}, "seq": offset},
            prev_hash=prev_hash,
        )
        entries.append(entry)
        prev_hash = entry.hash
    return entries


def postgres_round_trip(entry: AuditEntry) -> AuditEntry:
    """Simulate storing an entry in PostgreSQL and reading it back.

    ``jsonb`` stores numbers as ``numeric`` and prints them without exponent
    (and without negative zero); the driver parses them back with ``json.loads``.
    ``timestamptz`` comes back in the session time zone.
    """

    def numeric_text(number: Decimal) -> str:
        text = format(number, "f")
        return text.removeprefix("-") if Decimal(text) == 0 else text

    def jsonb(value: Any) -> Any:
        if isinstance(value, dict):
            return "{" + ",".join(f"{json.dumps(k)}:{jsonb(v)}" for k, v in value.items()) + "}"
        if isinstance(value, list):
            return "[" + ",".join(jsonb(v) for v in value) + "]"
        if isinstance(value, Decimal):
            return numeric_text(value)
        return json.dumps(value)

    stored_text = jsonb(json.loads(json.dumps(entry.payload), parse_float=Decimal))
    berlin = timezone(timedelta(hours=1))
    return replace(entry, payload=json.loads(stored_text), ts=entry.ts.astimezone(berlin))


class TestCanonicalJson:
    def test_sorted_compact_and_unicode(self) -> None:
        assert chain.canonical_json({"b": 1, "a": ["ü", None]}) == '{"a":["ü",null],"b":1}'

    def test_datetime_and_decimal(self) -> None:
        berlin = timezone(timedelta(hours=1))
        value = {"at": datetime(2026, 3, 2, 9, 0, tzinfo=berlin), "qty": Decimal("1.50")}
        assert chain.canonical_json(value) == '{"at":"2026-03-02T08:00:00.000000Z","qty":"1.50"}'

    def test_rejects_unknown_types_and_nan(self) -> None:
        with pytest.raises(TypeError, match="set"):
            chain.canonical_json({"x": {1, 2}})
        with pytest.raises(ValueError, match="not JSON compliant"):
            chain.canonical_json({"x": float("nan")})

    def test_format_ts_requires_timezone(self) -> None:
        with pytest.raises(ValidationError, match="timezone-aware"):
            chain.format_ts(datetime(2026, 3, 2, 8, 0))


class TestBuildEntry:
    def test_first_entry_links_to_genesis(self) -> None:
        [entry] = make_chain(1)
        assert entry.prev_hash == chain.GENESIS_HASH == "0" * 64
        assert len(entry.hash) == 64
        assert entry.hash == chain.entry_hash(entry)

    def test_hash_covers_prev_hash_and_content(self) -> None:
        expected = hashlib.sha256(
            (
                chain.GENESIS_HASH + '{"action":"seed","actor_label":"system","actor_user_id":null,'
                '"entity_id":"PRESS01","entity_type":"machine","id":1,'
                '"payload":{},"ts":"2026-03-02T08:00:00.123456Z"}'
            ).encode()
        ).hexdigest()
        actual = chain.compute_hash(
            chain.GENESIS_HASH,
            entry_id=1,
            ts=T0,
            actor_user_id=None,
            actor_label="system",
            action="seed",
            entity_type="machine",
            entity_id="PRESS01",
            payload={},
        )
        assert actual == expected

    def test_normalises_timestamp_to_utc(self) -> None:
        berlin = timezone(timedelta(hours=1))
        entry = chain.build_entry(
            entry_id=1,
            ts=T0.astimezone(berlin),
            actor_user_id=None,
            actor_label="system",
            action="seed",
            entity_type="machine",
            entity_id="1",
            payload={},
            prev_hash=chain.GENESIS_HASH,
        )
        assert entry.ts == T0
        assert entry.ts.tzinfo is UTC

    def test_stores_json_native_payload(self) -> None:
        entry = chain.build_entry(
            entry_id=1,
            ts=T0,
            actor_user_id=1,
            actor_label="admin",
            action="product.update",
            entity_type="product",
            entity_id="1",
            payload={
                "at": T0,
                "price": Decimal("2.10"),
                "limits": (475.0, 525.0),
                "by_station": {7: -0.0},
                "huge": 1e20,
                "tiny": 1e-7,
            },
            prev_hash=chain.GENESIS_HASH,
        )
        assert entry.payload == {
            "at": "2026-03-02T08:00:00.123456Z",
            "price": "2.10",
            "limits": [475.0, 525.0],
            "by_station": {"7": 0.0},
            "huge": 10**20,
            "tiny": 1e-7,
        }
        assert chain.canonical_json(entry.payload).count("-0.0") == 0

    def test_rejects_naive_timestamp(self) -> None:
        with pytest.raises(ValidationError):
            chain.build_entry(
                entry_id=1,
                ts=datetime(2026, 3, 2),
                actor_user_id=None,
                actor_label="system",
                action="seed",
                entity_type="machine",
                entity_id="1",
                payload={},
                prev_hash=chain.GENESIS_HASH,
            )


class TestRoundTrip:
    def test_hash_is_stable_across_postgres_round_trip(self) -> None:
        payload = {
            "weights": [0.1, 499.95, 1e-7, 2.5e-300, 123456789.123],
            "big": 1e16,
            "negative_zero": -0.0,
            "integral_float": 500.0,
            "nested": {"z": [1, 2.0, {"deep": 3.14159}], "a": None, "flag": True},
            "text": "Prüfung ✓",
        }
        entry = chain.build_entry(
            entry_id=7,
            ts=T0,
            actor_user_id=3,
            actor_label="qa",
            action="signature.create",
            entity_type="batch",
            entity_id="12",
            payload=payload,
            prev_hash=chain.GENESIS_HASH,
        )
        reread = postgres_round_trip(entry)

        assert reread.ts.utcoffset() == timedelta(hours=1)
        assert reread.payload == entry.payload
        assert chain.entry_hash(reread) == entry.hash
        assert chain.verify([reread]).ok


class TestVerify:
    def test_intact_chain(self) -> None:
        entries = make_chain(5)
        assert chain.verify(entries) == chain.VerificationResult(
            ok=True, checked=5, first_broken_id=None, reason=None, last_hash=entries[-1].hash
        )

    def test_empty_chain_is_intact(self) -> None:
        result = chain.verify([])
        assert (result.ok, result.checked, result.last_hash) == (True, 0, chain.GENESIS_HASH)

    def test_page_by_page(self) -> None:
        entries = make_chain(6)
        first = chain.verify(entries[:3])
        second = chain.verify(entries[3:], prev_hash=first.last_hash)
        assert first.ok
        assert second.ok
        assert first.checked + second.checked == 6

    def test_page_without_previous_hash_is_broken(self) -> None:
        result = chain.verify(make_chain(6)[3:])
        assert (result.ok, result.first_broken_id) == (False, 4)

    def test_tampered_payload(self) -> None:
        entries = make_chain(4)
        entries[2] = replace(entries[2], payload={"state": "forged"})
        result = chain.verify(entries)
        assert result == chain.VerificationResult(
            ok=False,
            checked=3,
            first_broken_id=3,
            reason="stored hash does not match the entry content",
            last_hash=entries[1].hash,
        )

    def test_recomputed_hash_breaks_the_next_link(self) -> None:
        entries = make_chain(4)
        forged = replace(entries[1], actor_label="someone else")
        entries[1] = replace(forged, hash=chain.entry_hash(forged))
        result = chain.verify(entries)
        assert result.first_broken_id == 3
        assert result.reason == "prev_hash does not match the hash of the previous entry"

    def test_deleted_entry(self) -> None:
        entries = make_chain(4)
        del entries[1]
        assert chain.verify(entries).first_broken_id == 3

    def test_ids_must_increase(self) -> None:
        entries = make_chain(3)
        result = chain.verify([entries[0], entries[0]])
        assert result.first_broken_id == 1
        assert result.reason == "entry id 1 does not follow id 1"
        assert not chain.verify([entries[1], entries[0]], prev_hash=entries[0].hash).ok

    def test_unserialisable_stored_content_is_reported_not_raised(self) -> None:
        [entry] = make_chain(1)
        result = chain.verify([replace(entry, ts=entry.ts.replace(tzinfo=None))])
        assert result.ok is False
        assert result.reason is not None
        assert result.reason.startswith("entry content cannot be serialised")
