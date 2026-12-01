"""Hash chain of the audit trail (pure, no I/O).

Every entry stores the hash of its predecessor (``prev_hash``) and its own
hash over ``prev_hash`` plus a canonical JSON rendering of its content. Any
change to a stored entry, or deleting / reordering entries, breaks the chain
and ``verify`` reports where.

Round-trip stability. Entries are written to PostgreSQL (``ts`` as
``timestamptz``, ``payload`` as ``jsonb``) and verified after reading them
back, so the hash must only depend on what survives that round trip:

- ``ts`` is hashed as UTC ISO-8601 with exactly six fractional digits
  (``2026-01-31T12:00:00.000000Z``). PostgreSQL keeps microseconds, and the
  time zone the driver hands back does not matter.
- ``build_entry`` stores the payload *after* normalising it to JSON-native
  values: tuples become lists, keys become strings, datetimes ISO strings,
  ``Decimal`` strings. Floats are kept as floats except where ``jsonb``
  would not give the same float back: ``-0.0`` is stored as ``0.0`` (numeric
  has no negative zero) and floats of magnitude ``>= 1e16`` (always integral,
  printed by Python with an exponent but by ``jsonb`` as digits) are stored as
  ``int``. Every other finite float survives ``jsonb`` exactly, because
  Python's ``repr`` is the shortest string that parses back to the same float.
  NaN and infinity are rejected: they are not JSON.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from pressline.domain.errors import ValidationError
from pressline.domain.models import AuditEntry

GENESIS_HASH = "0" * 64
"""``prev_hash`` of the very first entry of the chain."""

_TS_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
_EXPONENT_FLOAT_THRESHOLD = 1e16


@dataclass(frozen=True, slots=True)
class VerificationResult:
    """Outcome of verifying (a page of) the chain.

    ``checked`` counts the entries examined, including a broken one.
    ``last_hash`` is the hash to pass as ``prev_hash`` when verifying the next
    page: the stored hash of the last intact entry (or the ``prev_hash`` the
    verification started from).
    """

    ok: bool
    checked: int
    first_broken_id: int | None
    reason: str | None
    last_hash: str


def _to_utc(ts: datetime) -> datetime:
    if ts.utcoffset() is None:
        raise ValidationError(f"audit timestamps must be timezone-aware, got {ts.isoformat()}")
    return ts.astimezone(UTC)


def format_ts(ts: datetime) -> str:
    """Render an aware datetime as UTC ISO-8601 with microseconds, the form that is hashed."""
    return _to_utc(ts).strftime(_TS_FORMAT)


def _json_default(value: object) -> str:
    if isinstance(value, datetime):
        return format_ts(value)
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"{type(value).__name__} is not JSON serialisable in the audit trail")


def canonical_json(obj: object) -> str:
    """Serialise ``obj`` deterministically: sorted keys, no whitespace, UTF-8, no NaN."""
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=_json_default,
    )


def compute_hash(
    prev_hash: str,
    *,
    entry_id: int,
    ts: datetime,
    actor_user_id: int | None,
    actor_label: str,
    action: str,
    entity_type: str,
    entity_id: str,
    payload: Mapping[str, Any],
) -> str:
    """Return ``sha256(prev_hash || canonical_json(content))`` as 64 hex characters."""
    content = {
        "id": entry_id,
        "ts": format_ts(ts),
        "actor_user_id": actor_user_id,
        "actor_label": actor_label,
        "action": action,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "payload": payload,
    }
    return hashlib.sha256((prev_hash + canonical_json(content)).encode("utf-8")).hexdigest()


def normalize_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Return the JSON-native form of ``payload`` that survives a ``jsonb`` round trip unchanged."""
    native: dict[str, Any] = json.loads(canonical_json(dict(payload)))
    return {key: _stabilize(value) for key, value in native.items()}


def _stabilize(value: Any) -> Any:
    if isinstance(value, float):
        if value == 0:
            return 0.0
        if abs(value) >= _EXPONENT_FLOAT_THRESHOLD:
            return int(value)
        return value
    if isinstance(value, list):
        return [_stabilize(item) for item in value]
    if isinstance(value, dict):
        return {key: _stabilize(item) for key, item in value.items()}
    return value


def build_entry(
    *,
    entry_id: int,
    ts: datetime,
    actor_user_id: int | None,
    actor_label: str,
    action: str,
    entity_type: str,
    entity_id: str,
    payload: Mapping[str, Any],
    prev_hash: str,
) -> AuditEntry:
    """Create the next chain entry with normalised ``ts`` (UTC) and payload, and its hash.

    The returned entry holds exactly the values that were hashed, so storing
    and re-reading it yields the same hash.
    """
    utc_ts = _to_utc(ts)
    stable_payload = normalize_payload(payload)
    entry_hash = compute_hash(
        prev_hash,
        entry_id=entry_id,
        ts=utc_ts,
        actor_user_id=actor_user_id,
        actor_label=actor_label,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        payload=stable_payload,
    )
    return AuditEntry(
        id=entry_id,
        ts=utc_ts,
        actor_user_id=actor_user_id,
        actor_label=actor_label,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        payload=stable_payload,
        prev_hash=prev_hash,
        hash=entry_hash,
    )


def entry_hash(entry: AuditEntry) -> str:
    """Recompute the hash an entry should have from its stored content and ``prev_hash``."""
    return compute_hash(
        entry.prev_hash,
        entry_id=entry.id,
        ts=entry.ts,
        actor_user_id=entry.actor_user_id,
        actor_label=entry.actor_label,
        action=entry.action,
        entity_type=entry.entity_type,
        entity_id=entry.entity_id,
        payload=entry.payload,
    )


def verify(entries: Iterable[AuditEntry], *, prev_hash: str = GENESIS_HASH) -> VerificationResult:
    """Verify entries in chain order, starting after an entry whose hash is ``prev_hash``.

    For each entry: its ``prev_hash`` must equal the previous entry's hash,
    its id must be greater than the previous id, and its stored hash must
    match the recomputed one. Stops at the first broken entry. To verify a
    long chain page by page, pass the previous result's ``last_hash``.
    """
    expected_prev = prev_hash
    previous_id: int | None = None
    checked = 0
    for entry in entries:
        checked += 1
        reason = _break_reason(entry, expected_prev, previous_id)
        if reason is not None:
            return VerificationResult(
                ok=False,
                checked=checked,
                first_broken_id=entry.id,
                reason=reason,
                last_hash=expected_prev,
            )
        expected_prev = entry.hash
        previous_id = entry.id
    return VerificationResult(
        ok=True, checked=checked, first_broken_id=None, reason=None, last_hash=expected_prev
    )


def _break_reason(entry: AuditEntry, expected_prev: str, previous_id: int | None) -> str | None:
    if previous_id is not None and entry.id <= previous_id:
        return f"entry id {entry.id} does not follow id {previous_id}"
    if entry.prev_hash != expected_prev:
        return "prev_hash does not match the hash of the previous entry"
    try:
        recomputed = entry_hash(entry)
    except (TypeError, ValueError, ValidationError) as exc:
        return f"entry content cannot be serialised: {exc}"
    if recomputed != entry.hash:
        return "stored hash does not match the entry content"
    return None
