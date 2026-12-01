"""Architecture fitness test: the core stays free of frameworks and I/O libraries.

The hexagonal core (``domain``, the pure audit chain and the ``ports``) may
only import the standard library and the inner layers. A stray
``import sqlalchemy`` in the domain would fail here, long before it shows up
as a coupling problem.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

import pressline

PACKAGE_ROOT = Path(pressline.__file__).parent

DOMAIN = ("pressline.domain",)
PORTS = ("pressline.domain", "pressline.ports")

ALLOWED_INTERNAL: dict[str, tuple[str, ...]] = {
    "domain": DOMAIN,
    "audit/chain.py": DOMAIN,
    "ports": PORTS,
}


def core_modules() -> list[tuple[Path, tuple[str, ...]]]:
    modules: list[tuple[Path, tuple[str, ...]]] = []
    for location, allowed in ALLOWED_INTERNAL.items():
        path = PACKAGE_ROOT / location
        files = sorted(path.rglob("*.py")) if path.is_dir() else [path]
        modules.extend((file, allowed) for file in files)
    return modules


def imported_modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            # Relative imports are reported as such and are not allowed.
            names.append("." * node.level + (node.module or ""))
    return names


def is_allowed(module: str, allowed_internal: tuple[str, ...]) -> bool:
    top_level = module.partition(".")[0]
    if top_level in sys.stdlib_module_names or top_level == "__future__":
        return True
    return any(module == prefix or module.startswith(prefix + ".") for prefix in allowed_internal)


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        pytest.param(path, allowed, id=str(path.relative_to(PACKAGE_ROOT)))
        for path, allowed in core_modules()
    ],
)
def test_core_imports_only_stdlib_and_inner_layers(path: Path, allowed: tuple[str, ...]) -> None:
    forbidden = [name for name in imported_modules(path) if not is_allowed(name, allowed)]
    assert forbidden == [], f"{path.name} imports {forbidden}; allowed: stdlib + {allowed}"


def test_core_modules_are_found() -> None:
    names = {path.name for path, _ in core_modules()}
    assert {"models.py", "spc.py", "alarms.py", "chain.py", "repositories.py"} <= names


@pytest.mark.parametrize(
    "module", ["sqlalchemy.orm", "fastapi", "pydantic", "asyncua", "structlog", "pressline.api"]
)
def test_checker_rejects_framework_imports(module: str) -> None:
    assert not is_allowed(module, PORTS)


def test_checker_rejects_relative_imports() -> None:
    assert not is_allowed(".models", DOMAIN)
