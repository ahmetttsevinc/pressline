"""Parsing submitted HTML form values with per-field error messages.

Form fields arrive as text. Instead of letting a non-number fail the whole
request with a 422 page, handlers parse with ``FormErrors`` and show every
problem next to its field; rules beyond the type (ranges, uniqueness) stay
in the services, whose ``ValidationError`` text is shown at the top of the
form (key ``FORM``).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Final

FORM: Final = "form"
"""Key of errors that belong to the form as a whole."""


@dataclass
class FormErrors:
    """Collects field errors while parsing; empty means the input parsed cleanly."""

    messages: dict[str, str] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.messages)

    def add(self, name: str, message: str) -> None:
        """Record the first error of field ``name``."""
        self.messages.setdefault(name, message)

    def integer(self, name: str, raw: str, label: str) -> int:
        """Parse a whole number; records an error and returns 0 if it is not one."""
        try:
            return int(raw.strip())
        except ValueError:
            self.add(name, f"{label} must be a whole number.")
            return 0

    def number(self, name: str, raw: str, label: str) -> float:
        """Parse a finite decimal number (``,`` accepted as decimal separator)."""
        try:
            value = float(raw.strip().replace(",", "."))
        except ValueError:
            value = math.nan
        if not math.isfinite(value):
            self.add(name, f"{label} must be a number.")
            return 0.0
        return value

    def required(self, name: str, raw: str, label: str) -> str:
        """Return the stripped text; records an error if it is empty."""
        value = raw.strip()
        if not value:
            self.add(name, f"{label} is required.")
        return value
