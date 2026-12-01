"""Entry point based discovery of data source adapters.

Adapters register in the ``pressline.adapters`` entry point group of their
distribution's metadata, for example in ``pyproject.toml``::

    [project.entry-points."pressline.adapters"]
    opcua = "pressline.adapters.opcua_source:OpcUaAdapter"

The entry point name is the ``type`` used in the configuration
(``AdapterConfig``). An adapter class is called as
``cls(config.name, **config.options)`` and must satisfy the
``DataSourceAdapter`` protocol. A new data source is therefore a new installed
package; nothing in the core has to change.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from importlib.metadata import EntryPoint, entry_points
from typing import Any

from pressline.config import AdapterConfig
from pressline.ports.data_source import DataSourceAdapter

ENTRY_POINT_GROUP = "pressline.adapters"

AdapterFactory = Callable[..., Any]
"""What an entry point resolves to: usually the adapter class itself."""


class AdapterRegistryError(Exception):
    """An adapter cannot be loaded or built from its configuration."""


class UnknownAdapterTypeError(AdapterRegistryError, LookupError):
    """No installed distribution provides an adapter with the requested type name."""


def _entry_points() -> dict[str, EntryPoint]:
    return {ep.name: ep for ep in entry_points(group=ENTRY_POINT_GROUP)}


def available_adapter_types() -> list[str]:
    """Return the names of all installed adapter types, sorted."""
    return sorted(_entry_points())


def load_adapter_factory(type_name: str) -> AdapterFactory:
    """Import and return the class registered under ``type_name``.

    Raises ``UnknownAdapterTypeError`` (listing the available types) if no such
    entry point exists, ``AdapterRegistryError`` if it cannot be imported.
    """
    entry_point = _entry_points().get(type_name)
    if entry_point is None:
        available = ", ".join(available_adapter_types()) or "none"
        raise UnknownAdapterTypeError(
            f"unknown adapter type {type_name!r}; installed types: {available}"
        )
    try:
        factory: AdapterFactory = entry_point.load()
    except (ImportError, AttributeError) as exc:
        raise AdapterRegistryError(
            f"adapter type {type_name!r} ({entry_point.value}) cannot be loaded: {exc}"
        ) from exc
    return factory


def build_adapter(config: AdapterConfig) -> DataSourceAdapter:
    """Instantiate the adapter described by ``config``.

    Raises ``AdapterRegistryError`` when the type is unknown, the options do not
    fit the adapter's constructor, or the result is not a ``DataSourceAdapter``.
    """
    factory = load_adapter_factory(config.type)
    try:
        adapter = factory(config.name, **config.options)
    except (TypeError, ValueError) as exc:
        raise AdapterRegistryError(
            f"adapter {config.name!r} of type {config.type!r} rejected its options: {exc}"
        ) from exc
    if not isinstance(adapter, DataSourceAdapter):
        raise AdapterRegistryError(
            f"adapter type {config.type!r} does not implement DataSourceAdapter"
        )
    return adapter


def build_enabled_adapters(configs: Iterable[AdapterConfig]) -> list[DataSourceAdapter]:
    """Build every enabled adapter; adapter names must be unique."""
    enabled = [config for config in configs if config.enabled]
    names = [config.name for config in enabled]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise AdapterRegistryError(f"adapter names must be unique, duplicated: {duplicates}")
    return [build_adapter(config) for config in enabled]
