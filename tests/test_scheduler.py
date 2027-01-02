import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select, update

from iboot.core.database import Database
from iboot.core.http import Problem
from iboot.models import Job, Run
from iboot.modules.jobs import Scheduler, preview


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


def test_six_fields_and_legacy_utc() -> None:
    now = datetime(2027, 1, 1, tzinfo=UTC)
    assert preview("0 0 9 * * *", now, "Asia/Shanghai")[0].astimezone(UTC).hour == 1
    assert preview("0 9 * * *", now, "Asia/Shanghai")[0].hour == 9
