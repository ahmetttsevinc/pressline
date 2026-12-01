"""PostgreSQL / TimescaleDB adapters for the repository ports.

Layout:

- ``tables``: SQLAlchemy 2.0 ORM mappings (the schema the migrations create)
- ``db``: async engine and session factory construction
- ``uow``: ``SqlAlchemyUnitOfWork``, the transaction boundary
- ``repositories``: one module per aggregate, mapping rows to domain dataclasses
- ``notify``: ``pg_notify`` publisher and a reconnecting ``LISTEN`` client
- ``policies``: TimescaleDB compression / retention policies (applied by the seed)
- ``migrations``: Alembic helpers (head check for ``/readyz``)
- ``maintenance``: destructive helpers for tests and ``seed --reset``
"""

from __future__ import annotations

TIMESCALEDB_IMAGE = "timescale/timescaledb:2.17.2-pg16"
"""The pinned TimescaleDB image the schema is developed and tested against.

Integration tests start this image through testcontainers; ``docker-compose.yml``
pins the same tag.
"""
