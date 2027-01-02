import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select, update

from iboot.core.database import Database
from iboot.core.http import Problem
from iboot.models import Audit, Job, Run
from iboot.modules.jobs import Scheduler, cleanup, preview, should_refresh, trigger_for


async def test_lifecycle(live: FastAPI) -> None:
    db: Database = live.state.db
    slow, quick = uuid4().hex, uuid4().hex
    started = asyncio.Event()
    finished = asyncio.Event()

    async def wait(db: Database, value: str) -> str:
        started.set()
        await asyncio.Event().wait()
        return "done"

    async def report(db: Database, value: str) -> str:
        finished.set()
        return "ok"

    scheduler = Scheduler(db, {slow: wait, quick: report})
    names = [slow, quick]
    await scheduler.register()
    try:
        async with db.sessions.begin() as session:
            job = await session.get(Job, slow)
            assert job and not job.enabled
            await session.execute(
                update(Job).where(Job.name.in_(names)).values(enabled=True, cron="* * * * * *")
            )
        loop = asyncio.create_task(scheduler.loop())
        try:
            async with asyncio.timeout(5):
                await started.wait()
                await finished.wait()
            with pytest.raises(Problem):
                scheduler.submit(job, "manual")
        finally:
            loop.cancel()
            await asyncio.gather(loop, return_exceptions=True)
            await scheduler.stop(0.25)
        async with db.sessions.begin() as session:
            run = await session.scalar(select(Run).where(Run.name == slow))
            assert run and run.success is False and run.trigger == "scheduled" and run.finished
            assert await session.scalar(select(Run.success).where(Run.name == quick))
            session.add(Run(name=slow, result="Running"))
        await scheduler.register()
        async with db.sessions() as session:
            assert await session.scalar(
                select(Run.id).where(Run.name == slow, Run.result == "Interrupted by restart")
            )
    finally:
        async with db.sessions.begin() as session:
            await session.execute(delete(Run).where(Run.name.in_(names)))
            await session.execute(delete(Job).where(Job.name.in_(names)))


async def test_cleanup_respects_retention(live: FastAPI) -> None:
    db = live.state.db
    db.settings.audit_retention_days = 30
    db.settings.run_retention_days = 30
    names = [uuid4().hex, uuid4().hex]
    async with db.sessions.begin() as session:
        session.add_all(
            [
                Audit(
                    username="old",
                    action="test",
                    status=200,
                    trace=names[0],
                    created=datetime.now(UTC) - timedelta(days=31),
                ),
                Audit(
                    username="new",
                    action="test",
                    status=200,
                    trace=names[1],
                    created=datetime.now(UTC),
                ),
                Run(
                    name=names[0],
                    result="done",
                    success=True,
                    finished=datetime.now(UTC) - timedelta(days=31),
                ),
                Run(name=names[0], result="running", success=None),
            ]
        )
    try:
        await cleanup(db, "")
        async with db.sessions() as session:
            assert await session.scalar(select(Audit.id).where(Audit.trace == names[0])) is None
            assert await session.scalar(select(Audit.id).where(Audit.trace == names[1]))
            assert (
                await session.scalar(
                    select(Run.id).where(Run.name == names[0], Run.finished.is_not(None))
                )
                is None
            )
            assert await session.scalar(
                select(Run.id).where(Run.name == names[0], Run.success.is_(None))
            )
    finally:
        async with db.sessions.begin() as session:
            await session.execute(delete(Audit).where(Audit.trace == names[1]))
            await session.execute(delete(Run).where(Run.name == names[0]))


def test_six_fields_and_legacy_utc() -> None:
    now = datetime(2027, 1, 1, tzinfo=UTC)
    assert preview("0 0 9 * * *", now, "Asia/Shanghai")[0].astimezone(UTC).hour == 1
    assert preview("0 9 * * *", now, "Asia/Shanghai")[0].hour == 9


def test_refresh_waits_for_due_job() -> None:
    now = datetime(2027, 1, 1, tzinfo=UTC)
    due = now - timedelta(seconds=1)
    trigger = trigger_for("* * * * * *", "UTC")
    schedules = [(Job(name="due"), trigger, due)]
    assert not should_refresh(False, now, now, schedules)
    assert not should_refresh(True, now, now, schedules)
    assert should_refresh(True, now, now, [])
