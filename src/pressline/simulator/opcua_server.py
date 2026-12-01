"""OPC UA server exposing the simulated press (address space per PRD 6.2).

::

    Objects/
      Press01/
        State              String   (STOPPED|RUNNING|FAULT)
        TurretSpeedRpm     Double
        StationCount       UInt16
        LastRevolution/
          RevolutionId     UInt64
          Timestamp        DateTime
          PreForceKn       Double[]
          MainForceKn      Double[]
          EjectionForceN   Double[]
          WeightMg         Double[]

Node ids are string ids that mirror the browse path, e.g.
``ns=<idx>;s=Press01.LastRevolution.RevolutionId``.

``RevolutionId`` is the commit marker: per revolution the arrays and the
timestamp are written first and ``RevolutionId`` last. Clients subscribe to
``RevolutionId`` only and read the sibling nodes when it changes.
``RevolutionId`` is 0 until the first revolution is published; real ids start at 1.
"""

from __future__ import annotations

from datetime import UTC, datetime

from asyncua import ua
from asyncua.common.node import Node
from asyncua.server.server import Server

from pressline.logging import get_logger
from pressline.simulator.model import MachineState, RevolutionSample

log = get_logger(__name__)

DEFAULT_OBJECT_NAME = "Press01"


def _node_id(path: str, namespace_index: int) -> ua.NodeId:
    """String node id that mirrors the browse path, e.g. ``Press01.StationCount``."""
    return ua.NodeId(ua.String(path), ua.Int16(namespace_index))


class PressOpcUaServer:
    """An asyncua server with the press address space and typed update methods.

    One instance serves one start/stop cycle; create a new instance to serve
    again (the runtime does this when it restarts the server).
    """

    def __init__(
        self,
        endpoint: str,
        namespace_uri: str,
        station_count: int,
        *,
        object_name: str = DEFAULT_OBJECT_NAME,
    ) -> None:
        self._endpoint = endpoint
        self._namespace_uri = namespace_uri
        self._station_count = station_count
        self._object_name = object_name
        self._server: Server | None = None
        self._nodes: dict[str, Node] = {}
        self.namespace_index: int | None = None

    @property
    def endpoint(self) -> str:
        """The endpoint URL the server listens on."""
        return self._endpoint

    @property
    def running(self) -> bool:
        """True between a successful ``start`` and ``stop``."""
        return self._server is not None

    async def start(self, state: MachineState, rpm: float) -> None:
        """Build the address space with initial values and start listening."""
        server = Server()
        await server.init()
        server.set_endpoint(self._endpoint)
        server.set_server_name("PressLine simulated tablet press")
        server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
        idx = await server.register_namespace(self._namespace_uri)
        await self._build_address_space(server, idx, state, rpm)
        await server.start()
        self._server = server
        self.namespace_index = idx
        log.info("opcua_server_started", endpoint=self._endpoint, namespace_index=idx)

    async def stop(self) -> None:
        """Stop listening. Safe to call when not running."""
        server, self._server = self._server, None
        if server is None:
            return
        await server.stop()
        self._nodes.clear()
        log.info("opcua_server_stopped", endpoint=self._endpoint)

    async def set_state(self, state: MachineState) -> None:
        """Publish the machine state."""
        await self._write("State", ua.Variant(state.value, ua.VariantType.String))

    async def set_rpm(self, rpm: float) -> None:
        """Publish the turret speed."""
        await self._write("TurretSpeedRpm", ua.Variant(rpm, ua.VariantType.Double))

    async def publish_revolution(self, sample: RevolutionSample) -> None:
        """Publish one revolution: arrays and timestamp first, ``RevolutionId`` last."""
        arrays = {
            "PreForceKn": sample.pre_force_kn,
            "MainForceKn": sample.main_force_kn,
            "EjectionForceN": sample.ejection_force_n,
            "WeightMg": sample.weight_mg,
        }
        for name, values in arrays.items():
            await self._write(name, ua.Variant(list(values), ua.VariantType.Double))
        await self._write("Timestamp", ua.Variant(sample.ts, ua.VariantType.DateTime))
        await self._write("TurretSpeedRpm", ua.Variant(sample.rpm, ua.VariantType.Double))
        await self._write("RevolutionId", ua.Variant(sample.revolution_id, ua.VariantType.UInt64))

    async def _write(self, name: str, variant: ua.Variant) -> None:
        """Write a value to a node by its short name; silently skipped when stopped."""
        if self._server is None:
            return
        node = self._nodes[name]
        value = ua.DataValue(variant)
        await self._server.write_attribute_value(node.nodeid, value)

    async def _build_address_space(
        self, server: Server, idx: int, state: MachineState, rpm: float
    ) -> None:
        """Create the press object, its variables and the ``LastRevolution`` folder."""
        root = self._object_name
        press = await server.nodes.objects.add_object(_node_id(root, idx), f"{idx}:{root}")
        scalars = {
            "State": ua.Variant(state.value, ua.VariantType.String),
            "TurretSpeedRpm": ua.Variant(rpm, ua.VariantType.Double),
            "StationCount": ua.Variant(self._station_count, ua.VariantType.UInt16),
        }
        for name, variant in scalars.items():
            self._nodes[name] = await press.add_variable(
                _node_id(f"{root}.{name}", idx), f"{idx}:{name}", variant
            )
        last = await press.add_object(
            _node_id(f"{root}.LastRevolution", idx), f"{idx}:LastRevolution"
        )
        revolution_scalars = {
            "RevolutionId": ua.Variant(0, ua.VariantType.UInt64),
            "Timestamp": ua.Variant(datetime.now(UTC), ua.VariantType.DateTime),
        }
        for name, variant in revolution_scalars.items():
            self._nodes[name] = await last.add_variable(
                _node_id(f"{root}.LastRevolution.{name}", idx), f"{idx}:{name}", variant
            )
        empty = [0.0] * self._station_count
        for name in ("PreForceKn", "MainForceKn", "EjectionForceN", "WeightMg"):
            node = await last.add_variable(
                _node_id(f"{root}.LastRevolution.{name}", idx),
                f"{idx}:{name}",
                ua.Variant(empty, ua.VariantType.Double),
            )
            await node.write_value_rank(ua.ValueRank.OneDimension)
            self._nodes[name] = node
