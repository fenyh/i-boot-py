import asyncio
import logging
import shutil
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger
from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field, computed_field
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from iboot.core.database import Database, Session, after_commit
from iboot.core.errors import Error
from iboot.core.http import Problem, Result
from iboot.core.pagination import Page, Paging, paginate
from iboot.models import Audit, Challenge, Job, LoginLimit, LoginSession, Run, UploadSession

from .auth import Current, permissions, require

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
    success: bool | None
    finished: datetime | None
    trigger: str

    @computed_field
    def duration_ms(self) -> int | None:
        return int((self.finished - self.started).total_seconds() * 1000) if self.finished else None


def trigger_for(cron: str, zone: str) -> CronTrigger:
    try:
        parts = cron.split()
        if len(parts) == 5:
            return CronTrigger.from_crontab(cron, timezone=UTC)
        second, minute, hour, day, month, weekday = parts
        return CronTrigger(
            second=second,
            minute=minute,
            hour=hour,
            day=day,
            month=month,
            day_of_week=weekday,
            timezone=ZoneInfo(zone),
        )
    except ValueError as exc:
        raise Problem(Error.INVALID_CRON, "Invalid five or six field cron expression") from exc


def preview(cron: str, now: datetime, zone: str = "UTC") -> list[datetime]:
    trigger = trigger_for(cron, zone)
    times: list[datetime] = []
    for _ in range(3):
        following = trigger.get_next_fire_time(None, now)
        if following is None:
            raise Problem(Error.INVALID_CRON, "Schedule has no future run")
        times.append(following)
        now = following + timedelta(seconds=1)
    return times


def should_refresh(
    changed: bool,
    now: datetime,
    refresh: datetime,
    schedules: list[tuple[Job, CronTrigger, datetime]],
) -> bool:
    due_now = any(due <= now for _, _, due in schedules)
    return (changed or now >= refresh) and not due_now


async def cleanup(db: Database, parameter: str) -> str:
    async with db.sessions.begin() as session:
        expired = await session.scalars(
            select(UploadSession.key).where(UploadSession.expires <= func.now())
        )
        directories = list(expired)
        await session.execute(delete(LoginSession).where(LoginSession.expires_at <= func.now()))
        await session.execute(delete(LoginLimit).where(LoginLimit.expires <= func.now()))
        await session.execute(delete(Challenge).where(Challenge.expires <= func.now()))
        await session.execute(delete(UploadSession).where(UploadSession.key.in_(directories)))
        for statement in cleanup_statements(db):
            await session.execute(statement)
    if directories:
        root = db.settings.upload_dir
        base = root if root.is_absolute() else Path.cwd() / root
        await asyncio.to_thread(
            lambda: [shutil.rmtree(base / "parts" / key, ignore_errors=True) for key in directories]
        )
    return "Expired sessions and challenges removed"


def cleanup_statements(db: Database) -> list[Any]:
    limits = []
    if db.settings.audit_retention_days:
        limits.append(
            delete(Audit).where(
                Audit.id.in_(
                    select(Audit.id)
                    .where(
                        Audit.created
                        < func.now() - timedelta(days=db.settings.audit_retention_days)
                    )
                    .limit(db.settings.cleanup_batch_size)
                )
            )
        )
    if db.settings.run_retention_days:
        limits.append(
            delete(Run).where(
                Run.id.in_(
                    select(Run.id)
                    .where(
                        Run.finished.is_not(None),
                        Run.finished < func.now() - timedelta(days=db.settings.run_retention_days),
                    )
                    .limit(db.settings.cleanup_batch_size)
                )
            )
        )
    return limits


type Handler = Callable[[Database, str], Awaitable[str]]


class Scheduler:
    def __init__(self, db: Database, handlers: dict[str, Handler]):
        self.db = db
        self.handlers = handlers
        self.running: dict[str, asyncio.Task[RunView]] = {}
        self.changed = asyncio.Event()
        self.stopping = False

    async def register(self) -> None:
        async with self.db.sessions.begin() as session:
            await session.execute(
                update(Run)
                .where(Run.success.is_(None))
                .values(success=False, finished=func.now(), result="Interrupted by restart")
            )
            for name in self.handlers:
                await session.execute(
                    insert(Job)
                    .values(
                        name=name,
                        enabled=False,
                        description=name,
                        parameter="",
                        cron="0 */5 * * * *",
                    )
                    .on_conflict_do_nothing()
                )

    def submit(
        self, job: Job, trigger: str, accepted: asyncio.Future[int] | None = None
    ) -> asyncio.Task[RunView]:
        if self.stopping or job.name in self.running:
            raise Problem(Error.WRITE_CONFLICT, "Job busy or shutting down")
        if job.name not in self.handlers:
            raise Problem(Error.JOB_NOT_FOUND, "Handler unavailable")
        task = asyncio.create_task(self.execute(job, trigger, accepted))
        self.running[job.name] = task
        task.add_done_callback(lambda done: self.completed(job.name, done, accepted))
        return task

    def completed(
        self, name: str, task: asyncio.Task[RunView], accepted: asyncio.Future[int] | None
    ) -> None:
        if accepted is not None and not accepted.done():
            accepted.set_exception(Problem(Error.DATABASE_UNAVAILABLE, "Unable to start job"))
        del self.running[name]
        if not task.cancelled() and (exc := task.exception()):
            logger.error("Job record failed: %s", name, exc_info=exc)

    async def execute(
        self, job: Job, trigger: str, accepted: asyncio.Future[int] | None
    ) -> RunView:
        async with self.db.sessions.begin() as session:
            record = Run(
                name=job.name, trigger=trigger, result="Running", started=datetime.now(UTC)
            )
            session.add(record)
            await session.flush()
        if accepted is not None and not accepted.done():
            accepted.set_result(record.id)
        success = False
        result = "Interrupted"
        try:
            result = await self.handlers[job.name](self.db, job.parameter)
            success = True
        except Exception as exc:
            logger.exception("Job %s run %s failed", job.name, record.id)
            result = type(exc).__name__
        finally:
            async with self.db.sessions.begin() as session:
                session.add(record)
                record.success = success
                record.result = result
                record.finished = datetime.now(UTC)
        return RunView.model_validate(record, from_attributes=True)

    async def stop(self, grace: float = 30) -> None:
        self.stopping = True
        if self.running:
            _, pending = await asyncio.wait(list(self.running.values()), timeout=grace)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    async def loop(self) -> None:
        schedules: list[tuple[Job, CronTrigger, datetime]] = []
        refresh = datetime.min.replace(tzinfo=UTC)
        while True:
            now = datetime.now(UTC)
            if should_refresh(self.changed.is_set(), now, refresh, schedules):
                self.changed.clear()
                try:
                    async with self.db.sessions() as session:
                        jobs = (await session.scalars(select(Job).where(Job.enabled))).all()
                except Exception:
                    logger.exception("Schedule load failed")
                    await asyncio.sleep(2)
                    continue
                schedules = []
                for job in jobs:
                    try:
                        trigger = trigger_for(job.cron, self.db.settings.job_timezone)
                        due = trigger.get_next_fire_time(None, now)
                        if due:
                            schedules.append((job, trigger, due))
                    except Exception:
                        logger.exception("Invalid schedule %s", job.name)
                refresh = now + timedelta(minutes=1)
            for index, (job, trigger, due) in enumerate(schedules):
                if due <= now:
                    try:
                        self.submit(job, "scheduled")
                    except Problem as exc:
                        logger.warning("Skipped %s: %s", job.name, exc.detail)
                    following = trigger.get_next_fire_time(
                        None, now.replace(microsecond=0) + timedelta(seconds=1)
                    )
                    schedules[index] = (job, trigger, following or refresh)
            wake = min([refresh, *(due for _, _, due in schedules)])
            try:
                await asyncio.wait_for(
                    self.changed.wait(), (wake - datetime.now(UTC)).total_seconds()
                )
            except TimeoutError:
                pass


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
async def upcoming(
    cron: Annotated[str, Query(max_length=120)], request: Request, session: Session
) -> Result[list[datetime]]:
    await session.close()
    return Result(
        data=await asyncio.to_thread(
            preview, cron, datetime.now(UTC), request.app.state.db.settings.job_timezone
        )
    )


@router.put("/{name}")
async def configure(
    name: str, body: Schedule, session: Session, request: Request, user: Current
) -> Result[None]:
    grants = set(await session.scalars(permissions(user)))
    if not grants.intersection({"jobs:status", "jobs:configure"}):
        raise Problem(Error.FORBIDDEN, "Permission denied")
    await session.close()
    await asyncio.to_thread(
        preview, body.cron, datetime.now(UTC), request.app.state.db.settings.job_timezone
    )
    job = await session.get(Job, name)
    if not job:
        raise Problem(Error.JOB_NOT_FOUND, "Unknown job")
    for key, value in body.model_dump().items():
        permission = "jobs:status" if key == "enabled" else "jobs:configure"
        if value != getattr(job, key) and permission not in grants:
            raise Problem(Error.FORBIDDEN, "Permission denied")
        setattr(job, key, value)
    after_commit(request, request.app.state.scheduler.changed.set)
    return Result(data=None)


@router.post("/{name}/run", status_code=202, dependencies=[require("jobs:run")])
async def start(name: str, request: Request, session: Session) -> Result[int]:
    job = await session.get(Job, name)
    if not job:
        raise Problem(Error.JOB_NOT_FOUND, "Unknown job")
    await session.close()
    scheduler: Scheduler = request.app.state.scheduler
    accepted: asyncio.Future[int] = asyncio.get_running_loop().create_future()
    scheduler.submit(job, "manual", accepted)
    return Result(data=await accepted)
