"""Adapter discovery through the ``pressline.adapters`` entry point group.

The fake adapter is installed the way a third-party package would be: a
distribution (``*.dist-info`` with ``entry_points.txt``) on ``sys.path``. The
registry is not patched, which proves a new source needs no core change.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from pressline.adapters.csv_source import CsvAdapter
from pressline.adapters.opcua_source import OpcUaAdapter
from pressline.adapters.registry import (
    AdapterRegistryError,
    UnknownAdapterTypeError,
    available_adapter_types,
    build_adapter,
    build_enabled_adapters,
    load_adapter_factory,
)
from pressline.config import AdapterConfig
from pressline.ports.data_source import DataSourceAdapter

FAKE_MODULE = """
from datetime import UTC, datetime

from pressline.domain.models import RevolutionRecord, SourceKind, TabletMeasurement


class FakeAdapter:
    def __init__(self, name, *, machine_code, count=2):
        self.name = name
        self.machine_code = machine_code
        self.count = count

    async def start(self):
        '''Nothing to acquire.'''

    async def revolutions(self):
        for revolution_id in range(1, self.count + 1):
            yield RevolutionRecord(
                machine_code=self.machine_code,
                revolution_id=revolution_id,
                ts=datetime(2026, 1, 1, tzinfo=UTC),
                turret_speed_rpm=30.0,
                source=SourceKind.REST,
                measurements=(TabletMeasurement(1, 3.0, 20.0, 350.0, 500.0),),
            )

    async def stop(self):
        '''Nothing to release.'''


class NotAnAdapter:
    def __init__(self, name):
        self.name = name
"""


@pytest.fixture
def fake_distribution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Install a distribution that registers ``fake`` and ``broken`` adapter types."""
    (tmp_path / "pressline_fake_source.py").write_text(FAKE_MODULE, encoding="utf-8")
    dist_info = tmp_path / "pressline_fake_source-1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: pressline-fake-source\nVersion: 1.0\n", encoding="utf-8"
    )
    (dist_info / "entry_points.txt").write_text(
        textwrap.dedent(
            """
            [pressline.adapters]
            fake = pressline_fake_source:FakeAdapter
            not-an-adapter = pressline_fake_source:NotAnAdapter
            missing = pressline_fake_source:DoesNotExist
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))  # also invalidates importlib caches


def test_builtin_adapters_are_registered() -> None:
    assert {"opcua", "csv", "rest"} <= set(available_adapter_types())
    assert load_adapter_factory("opcua") is OpcUaAdapter
    assert load_adapter_factory("csv") is CsvAdapter


@pytest.mark.usefixtures("fake_distribution")
async def test_fake_adapter_from_another_distribution_is_discovered_and_built() -> None:
    assert "fake" in available_adapter_types()

    adapter = build_adapter(
        AdapterConfig(type="fake", name="third-party", options={"machine_code": "PRESS09"})
    )
    await adapter.start()
    records = [record async for record in adapter.revolutions()]
    await adapter.stop()

    assert isinstance(adapter, DataSourceAdapter)
    assert adapter.name == "third-party"
    assert [(r.machine_code, r.revolution_id) for r in records] == [("PRESS09", 1), ("PRESS09", 2)]


def test_unknown_type_names_the_installed_types() -> None:
    with pytest.raises(UnknownAdapterTypeError, match=r"unknown adapter type 'modbus'.*opcua"):
        build_adapter(AdapterConfig(type="modbus", name="m"))


@pytest.mark.usefixtures("fake_distribution")
def test_wrong_options_are_reported_as_registry_error() -> None:
    with pytest.raises(AdapterRegistryError, match="rejected its options"):
        build_adapter(AdapterConfig(type="fake", name="f", options={"colour": "red"}))


@pytest.mark.usefixtures("fake_distribution")
def test_class_not_implementing_the_port_is_refused() -> None:
    with pytest.raises(AdapterRegistryError, match="does not implement DataSourceAdapter"):
        build_adapter(AdapterConfig(type="not-an-adapter", name="n"))


@pytest.mark.usefixtures("fake_distribution")
def test_unloadable_entry_point_is_reported() -> None:
    with pytest.raises(AdapterRegistryError, match="cannot be loaded"):
        load_adapter_factory("missing")


def test_build_enabled_adapters_skips_disabled_ones() -> None:
    configs = [
        AdapterConfig(
            type="opcua",
            name="press01",
            options={"endpoint": "opc.tcp://press:4840/", "machine_code": "PRESS01"},
        ),
        AdapterConfig(type="does-not-exist", name="off", enabled=False),
    ]

    adapters = build_enabled_adapters(configs)

    assert [adapter.name for adapter in adapters] == ["press01"]


def test_adapter_names_must_be_unique() -> None:
    options = {"endpoint": "opc.tcp://press:4840/", "machine_code": "PRESS01"}
    configs = [AdapterConfig(type="opcua", name="same", options=options)] * 2

    with pytest.raises(AdapterRegistryError, match="unique"):
        build_enabled_adapters(configs)
