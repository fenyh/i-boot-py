import logging
from collections.abc import Mapping
from contextvars import ContextVar
from http import HTTPStatus
from time import perf_counter
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.middleware.base import RequestResponseEndpoint

from iboot.models import Audit

from .database import Database
from .errors import Error

logger = logging.getLogger(__name__)
trace_id: ContextVar[str] = ContextVar("trace_id", default="-")


class Envelope[T](BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    data: T
    trace_id: str = Field(default_factory=lambda: trace_id.get(), serialization_alias="traceId")


class Failure[T](Envelope[T]):
    code: int
    msg: str


class Result[T](Envelope[T]):
    code: int = 200
    msg: str = "ok"


class Issue(BaseModel):
    field: str
    reason: str


class Problem(HTTPException):
    def __init__(self, code: Error, message: str, headers: Mapping[str, str] | None = None):
        super().__init__(code.status, message, headers=headers)
        self.code = code


def failure(
    request: Request,
    status: int,
    code: int,
    message: str,
    details: Any = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    request.state.reason = message
    result = Failure[Any](
        code=code, msg=message, data=jsonable_encoder(details), trace_id=request.state.trace_id
    )
    response = JSONResponse(result.model_dump(by_alias=True), status, headers=headers)
    response.headers["X-Trace-Id"] = result.trace_id
    return response


WRITES = {"POST", "PUT", "DELETE", "PATCH"}


def audit_event(request: Request, status: int) -> Audit:
    route = request.scope.get("route")
    tags = getattr(route, "tags", None)
    return Audit(
        module=str(tags[0])[:80] if tags else "",
        operation=(getattr(route, "summary", None) or getattr(route, "name", ""))[:120],
        username=getattr(request.state, "actor", ""),
        ip=request.client.host if request.client else None,
        agent=request.headers.get("user-agent", "")[:256],
        duration_ms=int((perf_counter() - request.state.started) * 1000),
        reason=getattr(request.state, "reason", None),
        action=f"{request.method} {request.url.path}",
        status=status,
        trace=request.state.trace_id,
    )


def install_http(app: FastAPI) -> None:
    app.state.started = perf_counter()
    app.state.requests = app.state.failures = 0
    app.state.elapsed = 0.0

    @app.middleware("http")
    async def trace(request: Request, call_next: RequestResponseEndpoint) -> Response:
        request.state.trace_id = uuid4().hex
        token = trace_id.set(request.state.trace_id)
        try:
            started = request.state.started = perf_counter()
            flow = request.app.state.flow
            response: Response
            rule = flow.rules.get(request.url.path)
            try:
                content_length = request.headers.get("content-length")
                too_large = False
                if request.url.path.startswith("/api/files") and content_length:
                    try:
                        too_large = (
                            int(content_length) > request.app.state.db.settings.upload_max_bytes
                        )
                    except ValueError:
                        too_large = True
                if too_large:
                    raise Problem(Error.FILE_TOO_LARGE, "Request body is too large")
                if rule and rule.mode != "hot" and not await flow.allowed(request.url.path):
                    response = failure(request, 429, Error.RATE_LIMIT, "Too many requests")
                else:
                    response = await call_next(request)
            except Problem as exc:
                response = await http_error(request, exc)
            except Exception as exc:
                response = await unexpected(request, exc)
            if (
                not getattr(request.state, "audited", False)
                and request.method in WRITES
                and (hasattr(request.state, "actor") or response.status_code >= 400)
            ):
                db: Database = request.app.state.db
                try:
                    async with db.sessions.begin() as session:
                        session.add(audit_event(request, response.status_code))
                except Exception:
                    logger.exception("Could not persist audit event")
            app.state.requests += 1
            app.state.failures += int(response.status_code >= 500)
            app.state.elapsed += perf_counter() - started
            logger.info(
                "%s %s %d %.1fms",
                request.method,
                request.url.path,
                response.status_code,
                (perf_counter() - started) * 1000,
            )
            response.headers["X-Trace-Id"] = request.state.trace_id
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("Referrer-Policy", "same-origin")
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'",
            )
            return response
        finally:
            trace_id.reset(token)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> Response:
        code = exc.code if isinstance(exc, Problem) else exc.status_code * 100
        if isinstance(exc.detail, str):
            return failure(request, exc.status_code, code, exc.detail, headers=exc.headers)
        message = (
            HTTPStatus(exc.status_code).phrase
            if exc.status_code in HTTPStatus
            else "Request failed"
        )
        return failure(request, exc.status_code, code, message, exc.detail, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> Response:
        issues = [Issue(field=".".join(map(str, e["loc"])), reason=e["type"]) for e in exc.errors()]
        return failure(request, 422, 42200, "Invalid request", issues)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> Response:
        logger.exception("Unhandled request traceId=%s", request.state.trace_id)
        return failure(request, 500, 50000, "Internal server error")


def errors(*statuses: int) -> dict[int | str, dict[str, Any]]:
    return {
        status: {"model": Failure[list[Issue]] if status == 422 else Failure[None]}
        for status in statuses
    }
