# ADR 0002: PostgreSQL LISTEN/NOTIFY instead of a message broker

- Status: Accepted
- Date: 2026-12-01

## Context

The ingest service and the web service are separate processes. The dashboard
must show a new revolution less than one second after it was stored. The event
volume is small: at most 100 rpm, i.e. fewer than two revolutions per second per
machine. Every event belongs to a database write that has just happened.

## Decision

PostgreSQL `LISTEN/NOTIFY` is the only event channel; there is no Redis, MQTT or
message broker.

- The ingest pipeline calls `pg_notify('pressline_live', payload)` through the
  `EventPublisher` port **inside the same transaction** that stores the
  revolution (`persistence/notify.py`, `PgEventPublisher`). PostgreSQL delivers
  the notification on commit and discards it on rollback.
- The payload is a compact JSON summary (revolution id, batch id, per-station
  main force, mean weight, ids of new alarms), never raw rows. `encode_payload`
  rejects anything at or above PostgreSQL's 8000 byte limit.
- The web service holds one dedicated asyncpg connection that `LISTEN`s
  (`PgListener`). It reconnects with exponential backoff (0.5 s doubling to
  10 s), detects silently dead connections with a periodic `SELECT 1`, and
  hands payloads to a single consumer, which fans them out to the WebSocket
  clients (`/ws/live`).

## Consequences

- No additional infrastructure to deploy, secure, monitor or explain.
- Events and data cannot disagree: a notification exists if and only if the
  write committed.
- Delivery is at-most-once. Notifications sent while the listener reconnects
  are lost, and a slow consumer loses the oldest buffered payloads (bounded
  queue). That is acceptable for a live view: clients load current state over
  the REST API after (re)connecting.
- The payload limit forces summaries, which is also what the browser needs.
- `LISTEN` needs a long-lived connection; this is one reason the system runs on
  a long-lived host rather than on serverless infrastructure (ADR 0007).
- If PressLine ever needed durable, replayable streams across many consumers,
  this decision would have to be revisited.

## Alternatives considered

- **Redis pub/sub or streams**: one more service, and still not transactional
  with the PostgreSQL write (dual-write problem).
- **MQTT broker / RabbitMQ / Kafka**: right for plant-wide event distribution,
  heavy for a single-host demo with one producer and one consumer.
- **Polling the database from the web service**: simple, but trades latency
  against load and wakes up even when nothing happens.
- **Transactional outbox table plus relay**: durable, but solves a delivery
  guarantee that a live view does not need.
