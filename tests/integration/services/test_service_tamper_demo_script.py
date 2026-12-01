"""``scripts/tamper_audit_demo.py`` end to end: tamper, detect, restore."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncEngine
from tests.integration.services.service_helpers import T0

from pressline import seed as seed_module
from pressline.audit.service import AuditAction, AuditService
from pressline.auth.passwords import FAST_INSECURE_PARAMETERS, PasswordHasher
from pressline.config import DatabaseSettings, Settings
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.ports.clock import FixedClock

SCRIPT = Path(__file__).parents[3] / "scripts" / "tamper_audit_demo.py"


async def _run_script(*args: str) -> tuple[int, str]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(SCRIPT),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    output, _ = await process.communicate()
    assert process.returncode is not None
    return process.returncode, output.decode()


async def test_demo_script_breaks_the_chain_and_restores_it(
    clean_db: AsyncEngine,
    database_settings: DatabaseSettings,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    tmp_path: Path,
) -> None:
    await seed_module.seed(
        clean_db,
        Settings(database=database_settings),
        clock=FixedClock(T0),
        hasher=PasswordHasher(FAST_INSECURE_PARAMETERS),
    )
    async with uow_factory() as uow:
        entries = await uow.audit.list_ascending()
    signed = next(entry for entry in entries if entry.action == AuditAction.BATCH_SIGNED)
    audit = AuditService(FixedClock(T0))
    url_args = ("--database-url", database_settings.url, "--backup-file", str(tmp_path / "b.json"))

    code, output = await _run_script(*url_args)

    assert code == 0, output
    assert f"OK      chain intact: {len(entries)} entries verified" in output
    assert f"BROKEN  chain broken at entry #{signed.id}" in output
    result = await audit.verify(uow_factory)
    assert result.first_broken_id == signed.id

    code, output = await _run_script(*url_args)
    assert code == 2, output
    assert "run --restore first" in output

    code, output = await _run_script(*url_args, "--restore")
    assert code == 0, output
    assert (await audit.verify(uow_factory)).ok
    assert not (tmp_path / "b.json").exists()
