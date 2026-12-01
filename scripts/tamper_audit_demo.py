"""Tamper with the audit trail like a malicious DBA would, and watch the hash chain catch it.

Usage (local compose stack running, database reachable)::

    uv run python scripts/tamper_audit_demo.py            # verify, tamper, verify again
    uv run python scripts/tamper_audit_demo.py --restore  # put the original value back

What it does:

1. Verifies the audit hash chain: intact.
2. Acts as a superuser who bypasses the append-only trigger with
   ``SET LOCAL session_replication_role = replica`` and rewrites who performed
   one entry (by default the latest batch signature).
3. Verifies again: the chain is reported broken at exactly that entry. The
   UI ("Verify chain") and ``GET /api/v1/audit/verify`` show the same.

The trigger stops honest mistakes and ordinary application users; the hash
chain is what makes a privileged rewrite *detectable*. The original value is
kept in a small backup file so ``--restore`` can undo the demo.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from pressline.audit.service import AuditAction, AuditService
from pressline.config import DatabaseSettings, get_settings
from pressline.persistence.db import create_engine, create_session_factory
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.ports.clock import SystemClock

FORGED_ACTOR = "mallory"
DEFAULT_BACKUP = Path(tempfile.gettempdir()) / "pressline-tamper-backup.json"

_PICK_ENTRY = text(
    "SELECT id, action, entity_type, entity_id, actor_label FROM audit_log"
    " WHERE (CAST(:entry_id AS bigint) IS NULL AND action = :preferred_action)"
    "    OR id = CAST(:entry_id AS bigint)"
    " ORDER BY id DESC LIMIT 1"
)
_LATEST_ENTRY = text(
    "SELECT id, action, entity_type, entity_id, actor_label FROM audit_log ORDER BY id DESC LIMIT 1"
)
_BYPASS_TRIGGER = text("SET LOCAL session_replication_role = replica")
_SET_ACTOR = text("UPDATE audit_log SET actor_label = :label WHERE id = :entry_id")


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--database-url",
        help="postgresql+asyncpg:// URL (default: PRESSLINE_DATABASE__URL / config file)",
    )
    parser.add_argument(
        "--entry-id", type=int, help="audit entry to tamper with (default: latest BATCH_SIGNED)"
    )
    parser.add_argument(
        "--restore", action="store_true", help="undo a previous run using the backup file"
    )
    parser.add_argument(
        "--backup-file", type=Path, default=DEFAULT_BACKUP, help=f"default: {DEFAULT_BACKUP}"
    )
    return parser.parse_args(argv)


async def _verify(engine: AsyncEngine, step: str) -> bool:
    print(f"\n{step} Verifying the audit hash chain ...")
    uow_factory = SqlAlchemyUnitOfWorkFactory(create_session_factory(engine))
    result = await AuditService(SystemClock()).verify(uow_factory)
    if result.ok:
        print(f"    OK      chain intact: {result.checked} entries verified")
    else:
        print(f"    BROKEN  chain broken at entry #{result.first_broken_id}: {result.reason}")
        print(f"            ({result.checked} entries checked, the broken one included)")
    return result.ok


async def _tamper(engine: AsyncEngine, entry_id: int | None) -> dict[str, Any] | None:
    """Rewrite ``actor_label`` of one entry; return ``{entry_id, actor_label}`` of the original."""
    async with engine.begin() as connection:
        params = {"entry_id": entry_id, "preferred_action": AuditAction.BATCH_SIGNED.value}
        row = (await connection.execute(_PICK_ENTRY, params)).mappings().first()
        if row is None and entry_id is None:
            row = (await connection.execute(_LATEST_ENTRY)).mappings().first()
        if row is None:
            print("No matching audit entry found. Seed the database first.")
            return None
        entry: dict[str, Any] = dict(row)
        print(f"\n[2] Tampering with entry #{entry['id']} as a malicious DBA")
        print(
            f"    entry: {entry['action']} on {entry['entity_type']} {entry['entity_id']}, "
            f"performed by {entry['actor_label']!r}"
        )
        print("    SQL:   SET LOCAL session_replication_role = replica;  -- skips the trigger")
        print(f"           {_SET_ACTOR.text};  -- label={FORGED_ACTOR!r}, entry_id={entry['id']}")
        await connection.execute(_BYPASS_TRIGGER)
        await connection.execute(_SET_ACTOR, {"label": FORGED_ACTOR, "entry_id": entry["id"]})
    print(f"    done:  the row now claims {FORGED_ACTOR!r} performed the action")
    if not await _verify(engine, "[3]"):
        print("\nThe entry's hash no longer matches its content: the rewrite is detected.")
        print("Undo with: uv run python scripts/tamper_audit_demo.py --restore")
    return {"entry_id": entry["id"], "actor_label": entry["actor_label"]}


async def _restore(engine: AsyncEngine, backup: dict[str, Any]) -> bool:
    print(f"\n[1] Restoring entry #{backup['entry_id']}: actor_label = {backup['actor_label']!r}")
    async with engine.begin() as connection:
        await connection.execute(_BYPASS_TRIGGER)
        await connection.execute(
            _SET_ACTOR, {"label": backup["actor_label"], "entry_id": backup["entry_id"]}
        )
    return await _verify(engine, "[2]")


async def _run(url: str, args: argparse.Namespace, backup: dict[str, Any] | None) -> Any:
    engine = create_engine(DatabaseSettings(url=url), application_name="pressline-tamper-demo")
    try:
        if backup is not None:
            return await _restore(engine, backup)
        await _verify(engine, "[1]")
        return await _tamper(engine, args.entry_id)
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    """Run the demo; return the process exit code."""
    args = _parse_args(argv)
    url = args.database_url or get_settings().database.url
    backup_file: Path = args.backup_file
    print("PressLine audit trail tamper demo")
    print(f"Database: {make_url(url).render_as_string(hide_password=True)}")
    if args.restore:
        if not backup_file.exists():
            print(f"Nothing to restore: {backup_file} does not exist.")
            return 2
        backup = json.loads(backup_file.read_text(encoding="utf-8"))
        if not asyncio.run(_run(url, args, backup)):
            return 1
        backup_file.unlink()
        return 0
    if backup_file.exists():
        print(f"An earlier tampering is not undone yet ({backup_file}); run --restore first.")
        return 2
    original = asyncio.run(_run(url, args, None))
    if original is None:
        return 2
    backup_file.write_text(json.dumps(original), encoding="utf-8")
    print(f"(original value saved in {backup_file})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
