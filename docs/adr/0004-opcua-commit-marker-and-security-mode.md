# ADR 0004: OPC UA revolution "commit marker" pattern and security mode

- Status: Accepted
- Date: 2026-12-01

## Context

A revolution consists of four arrays (pre force, main force, ejection force,
weight, one entry per station), a timestamp and a revolution id. OPC UA has no
transaction across several variable nodes: a client that subscribes to each
array independently can receive a mix of two revolutions. The address space
should nevertheless stay simple, with standard data types, so any OPC UA
browser can inspect it.

The simulator's OPC UA server also needs a security mode. A real press would
sit in a segmented plant network; the demo runs inside a Docker network.

## Decision

**Commit marker.** The simulator (`simulator/opcua_server.py`) exposes

```
Objects/Press01/{State, TurretSpeedRpm, StationCount,
                 LastRevolution/{RevolutionId, Timestamp, PreForceKn,
                                 MainForceKn, EjectionForceN, WeightMg}}
```

with string node ids mirroring the browse path
(`ns=<idx>;s=Press01.LastRevolution.RevolutionId`). For every revolution it
writes the arrays and `Timestamp` first and `RevolutionId` **last**.
`RevolutionId` is 0 until the first revolution is published.

The ingest adapter subscribes to `RevolutionId` only (sampling interval 100 ms)
and, on every change, reads the sibling nodes. A value of 0 means "nothing
published yet" and is ignored.

**Security.** The demo server runs with `NoSecurity` and anonymous access, and
it is reachable only on the compose network (port 4840 is never published). A
production deployment against a real machine would use the `Basic256Sha256`
policy in `SignAndEncrypt` mode with application instance certificates on both
sides, an explicit trust list instead of auto-accepting certificates, and user
authentication for the client session.

## Consequences

- One notification per revolution, standard scalar and array types, no custom
  structure definitions.
- The pattern relies on the client reading the siblings before the next
  revolution is written. The shortest period is 0.6 s (100 rpm) against reads
  that take milliseconds. A client that falls further behind could pair arrays
  with the wrong id; reading `RevolutionId` in the same Read request as the
  arrays and discarding mismatches closes that window.
- Revolution ids published while a client is disconnected are lost for that
  client; the ingest pipeline reports them as a `DATA_GAP` (ADR 0009 explains
  why a simulator restart does not).
- `NoSecurity` is acceptable only because the endpoint never leaves the private
  container network; it is documented here so nobody mistakes it for a
  recommendation.

## Alternatives considered

- **A custom structured type (ExtensionObject) per revolution**: atomic by
  construction, but needs type dictionaries that generic clients and many
  libraries handle poorly.
- **Subscribing to all array nodes**: torn reads and four notifications per
  revolution.
- **OPC UA events or methods**: events carry fields atomically, but event
  history and filtering are less widely supported than data change
  subscriptions on simple servers.
- **OPC UA PubSub (UADP/MQTT)**: better for plant-wide distribution, overkill
  for one press and one consumer.
