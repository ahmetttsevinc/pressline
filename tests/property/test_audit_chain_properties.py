"""Property tests of the audit hash chain (PRD 14.2)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from pressline.audit import chain
from pressline.domain.models import AuditEntry

json_values = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(max_size=10),
    lambda children: (
        st.lists(children, max_size=3) | st.dictionaries(st.text(max_size=5), children, max_size=3)
    ),
    max_leaves=8,
)
payloads = st.dictionaries(st.text(max_size=8), json_values, max_size=4)
timestamps = st.datetimes(
    min_value=datetime(2000, 1, 1),
    max_value=datetime(2100, 1, 1),
    timezones=st.sampled_from(
        [UTC, timezone(timedelta(hours=2)), timezone(-timedelta(hours=5, minutes=30))]
    ),
)


@st.composite
def chains(draw: st.DrawFn) -> list[AuditEntry]:
    """A valid chain of 1 to 6 entries with increasing, possibly sparse ids."""
    length = draw(st.integers(min_value=1, max_value=6))
    entry_id = draw(st.integers(min_value=1, max_value=1_000))
    prev_hash = chain.GENESIS_HASH
    entries = []
    for _ in range(length):
        entry = chain.build_entry(
            entry_id=entry_id,
            ts=draw(timestamps),
            actor_user_id=draw(st.none() | st.integers(min_value=1, max_value=100)),
            actor_label=draw(st.text(min_size=1, max_size=10)),
            action=draw(st.sampled_from(["batch.start", "alarm.acknowledge", "login.success"])),
            entity_type=draw(st.sampled_from(["batch", "alarm", "user"])),
            entity_id=draw(st.text(min_size=1, max_size=6)),
            payload=draw(payloads),
            prev_hash=prev_hash,
        )
        entries.append(entry)
        prev_hash = entry.hash
        entry_id += draw(st.integers(min_value=1, max_value=3))
    return entries


def flip_hex(value: str, position: int) -> str:
    replacement = "1" if value[position] == "0" else "0"
    return value[:position] + replacement + value[position + 1 :]


@st.composite
def mutated_field(draw: st.DrawFn, entry: AuditEntry) -> dict[str, Any]:
    """A change of exactly one field of ``entry`` to a different value."""
    field = draw(
        st.sampled_from(
            [
                "id",
                "ts",
                "actor_user_id",
                "actor_label",
                "action",
                "entity_type",
                "entity_id",
                "payload",
                "prev_hash",
                "hash",
            ]
        )
    )
    suffix = draw(st.text(min_size=1, max_size=3))
    position = draw(st.integers(min_value=0, max_value=63))
    match field:
        case "id":
            new_value: Any = entry.id + draw(st.integers(min_value=1, max_value=5))
        case "ts":
            new_value = entry.ts + timedelta(microseconds=draw(st.integers(1, 10**9)))
        case "actor_user_id":
            new_value = 1 if entry.actor_user_id is None else entry.actor_user_id + 1
        case "payload":
            # The key is longer than any generated key, so it is always an addition.
            new_value = {**entry.payload, "__mutated__": draw(json_values)}
        case "prev_hash" | "hash":
            new_value = flip_hex(getattr(entry, field), position)
        case _:
            new_value = getattr(entry, field) + suffix
    return {field: new_value}


@given(entries=chains())
def test_generated_chain_verifies(entries: list[AuditEntry]) -> None:
    result = chain.verify(entries)
    assert result.ok
    assert result.checked == len(entries)
    assert result.last_hash == entries[-1].hash


@given(entries=chains())
def test_chain_survives_json_round_trip_of_payloads(entries: list[AuditEntry]) -> None:
    reread = [replace(e, payload=json.loads(json.dumps(e.payload))) for e in entries]
    assert chain.verify(reread).ok


@given(data=st.data(), entries=chains())
def test_any_single_field_mutation_is_detected_at_that_entry_or_the_next(
    data: st.DataObject, entries: list[AuditEntry]
) -> None:
    index = data.draw(st.integers(min_value=0, max_value=len(entries) - 1))
    original = entries[index]
    tampered = list(entries)
    tampered[index] = replace(original, **data.draw(mutated_field(original)))

    result = chain.verify(tampered)

    assert not result.ok
    next_id = entries[index + 1].id if index + 1 < len(entries) else None
    assert result.first_broken_id in {tampered[index].id, next_id}
