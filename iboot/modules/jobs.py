import asyncio
import logging
from datetime import UTC, datetime, timedelta

from apscheduler.triggers.cron import CronTrigger
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from iboot.core.database import Database, Session
from iboot.core.errors import Error
from iboot.core.http import Problem, Result
from iboot.core.pagination import Page, Paging, paginate
from iboot.models import Challenge, Job, LoginSession, Run, UploadSession

from .auth import require

router = APIRouter(prefix="/jobs", tags=["Jobs"])
logger = logging.getLogger(__name__)


class Schedule(BaseModel):
    cron: str = Field(max_length=120)
    parameter: str = Field("", max_length=1024)
    description: str = Field(max_length=200)
    enabled: bool


class JobView(Schedule):
    name: str


class RunView(BaseModel):
    id: int
    name: str
    started: datetime
    result: str
    success: bool


def preview(cron: str, now: datetime) -> list[datetime]:
    try:
        trigger = CronTrigger.from_crontab(cron, timezone=UTC)
    except ValueError as exc:
        raise Problem(Error.INVALID_CRON, "Invalid five-field UTC cron expression") from exc
    times: list[datetime] = []
    for _ in range(3):
        following = trigger.get_next_fire_time(None, now)
        if following is None:
            raise Problem(Error.INVALID_CRON, "Schedule has no future run")
        times.append(following)
        now = following + timedelta(seconds=1)
    return times


async def cleanup(db: Database, parameter: str) -> str:
    async with db.sessions.begin() as session:
        await session.execute(delete(LoginSession).where(LoginSession.expires_at <= func.now()))
        await session.execute(delete(Challenge).where(Challenge.expires <= func.now()))
        await session.execute(delete(UploadSession).where(UploadSession.expires <= func.now()))
    return "Expired sessions and challenges removed"


async def heartbeat(db: Database, parameter: str) -> str:
    return parameter or "ok"


handlers = {"cleanup": cleanup, "heartbeat": heartbeat}


async def execute(db: Database, job: Job) -> RunView:
    started = datetime.now(UTC)
    try:
        result = await handlers[job.name](db, job.parameter)
        success = True
    except Exception:
        logger.exception("Job %s failed", job.name)
        success, result = False, "Execution failed"
    async with db.sessions.begin() as session:
        record = Run(name=job.name, started=started, result=result, success=success)
        session.add(record)
        await session.flush()
        return RunView.model_validate(record, from_attributes=True)


async def scheduler(db: Database) -> None:
    # One scheduler process. Reload configuration at every minute boundary.
    while True:
        now = datetime.now(UTC)
        await asyncio.sleep(60 - now.second - now.microsecond / 1e6)
        tick = datetime.now(UTC).replace(second=0, microsecond=0)
        try:
            async with db.sessions() as session:
                jobs = (await session.scalars(select(Job).where(Job.enabled))).all()
            for job in jobs:
                if preview(job.cron, tick)[0] == tick:
                    await execute(db, job)
        except Exception:
            logger.exception("Schedule tick failed")


@router.get("", dependencies=[require("jobs:read")])
async def jobs(session: Session) -> Result[list[JobView]]:
    rows = await session.scalars(select(Job).order_by(Job.name))
    return Result(data=[JobView.model_validate(row, from_attributes=True) for row in rows])


@router.get("/runs", dependencies=[require("jobs:read")])
async def runs(session: Session, params: Paging) -> Result[Page[RunView]]:
    query = select(Run).order_by(Run.id.desc())
    if params.name:
        query = query.where(Run.name == params.name)
    return Result(data=await paginate(session, query, params, RunView))


@router.get("/preview", dependencies=[require("jobs:read")])
async def upcoming(cron: str) -> Result[list[datetime]]:
    return Result(data=preview(cron, datetime.now(UTC)))


@router.put("/{name}", dependencies=[require("jobs:write")])
async def configure(name: str, body: Schedule, session: Session) -> Result[None]:
    preview(body.cron, datetime.now(UTC))
    job = await session.get(Job, name)
    if not job:
        raise Problem(Error.JOB_NOT_FOUND, "Unknown job")
    for key, value in body.model_dump().items():
        setattr(job, key, value)
    return Result(data=None)


@router.post("/{name}/run", dependencies=[require("jobs:write")])
async def start(name: str, request: Request, session: Session) -> Result[RunView]:
    job = await session.get(Job, name)
    if not job:
        raise Problem(Error.JOB_NOT_FOUND, "Unknown job")
    await session.close()
    return Result(data=await execute(request.app.state.db, job))
