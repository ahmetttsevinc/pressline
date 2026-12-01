"""Pure input rules of the services: names, passwords, batch numbers, keys, diffs."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from pressline.domain.errors import ValidationError
from pressline.domain.models import ProductFields
from pressline.services._common import clean_text
from pressline.services.api_keys import generate_api_key, key_prefix
from pressline.services.batches import format_batch_number, validate_batch_number
from pressline.services.products import field_diff
from pressline.services.users import validate_password, validate_username

FIELDS = ProductFields(
    code="PARA-500",
    name="Paracetamol",
    target_weight_mg=500.0,
    weight_lsl_mg=475.0,
    weight_usl_mg=525.0,
    main_force_min_kn=10.0,
    main_force_max_kn=30.0,
    ejection_force_max_n=600.0,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("qa", "qa"), (" Max.Mustermann ", "max.mustermann"), ("op_2-b", "op_2-b")],
)
def test_valid_usernames_are_normalised(raw: str, expected: str) -> None:
    assert validate_username(raw) == expected


@pytest.mark.parametrize("raw", ["", "a", "-lead", "with space", "ümlaut", "x" * 65])
def test_invalid_usernames(raw: str) -> None:
    with pytest.raises(ValidationError, match="username"):
        validate_username(raw)


def test_password_policy() -> None:
    validate_password("12345678")
    validate_password("x" * 256)
    for bad in ("1234567", " " * 10, "x" * 257):
        with pytest.raises(ValidationError):
            validate_password(bad)


def test_batch_numbers() -> None:
    assert validate_batch_number("  PARA-500-20261130-01 ") == "PARA-500-20261130-01"
    assert format_batch_number("IBU-400", date(2026, 3, 9), 7) == "IBU-400-20260309-07"
    for bad in ("AB", "-B-1", "B 1", "B" * 41):
        with pytest.raises(ValidationError):
            validate_batch_number(bad)


def test_generated_api_keys_are_unique_and_parse_back_to_their_prefix() -> None:
    keys = [generate_api_key() for _ in range(50)]
    assert len({plaintext for _, plaintext in keys}) == 50
    for prefix, plaintext in keys:
        assert plaintext.startswith(f"plk_{prefix}_")
        assert key_prefix(plaintext) == prefix
        assert key_prefix(f"  {plaintext}\n") == prefix


@pytest.mark.parametrize(
    "bad", ["", "plk__secret", "plk_ABCDEF01_secret", "xyz_0123abcd_s", "plk_0123abcd_"]
)
def test_malformed_api_keys_have_no_prefix(bad: str) -> None:
    assert key_prefix(bad) is None


def test_field_diff_lists_only_changed_fields() -> None:
    changed = replace(FIELDS, name="Paracetamol 500", weight_usl_mg=524.0)
    assert field_diff(FIELDS, FIELDS) == {}
    assert field_diff(FIELDS, changed) == {
        "name": {"before": "Paracetamol", "after": "Paracetamol 500"},
        "weight_usl_mg": {"before": 525.0, "after": 524.0},
    }


def test_clean_text() -> None:
    assert clean_text("  hello ", "comment", min_length=3) == "hello"
    with pytest.raises(ValidationError, match="comment must not be empty"):
        clean_text("   ", "comment")
    with pytest.raises(ValidationError, match="at least 3"):
        clean_text(" ok ", "comment", min_length=3)
    with pytest.raises(ValidationError, match="at most 5"):
        clean_text("toolong", "comment", max_length=5)
