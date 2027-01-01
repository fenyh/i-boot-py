import logging
from collections.abc import Mapping
from contextvars import ContextVar
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException
from starlette.middleware.base import RequestResponseEndpoint

logger = logging.getLogger(__name__)
trace_id: ContextVar[str] = ContextVar("trace_id")


class Result[T](BaseModel):
    code: int = 200
    msg: str = "ok"
    data: T
    trace_id: str = Field(default_factory=lambda: trace_id.get(), serialization_alias="traceId")


class Issue(BaseModel):
    field: str
    reason: str


class Problem(HTTPException):
    def __init__(
        self, status: int, code: int, message: str, headers: Mapping[str, str] | None = None
    ):
        super().__init__(status, message, headers=headers)
        self.code = code


def failure(
    request: Request,
    status: int,
    code: int,
    message: str,
    issues: list[Issue] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    result: Result[list[Issue] | None] = Result(
        code=code, msg=message, data=issues, trace_id=request.state.trace_id
    )
    response = JSONResponse(result.model_dump(by_alias=True), status, headers=headers)
    response.headers["X-Trace-Id"] = result.trace_id
    return response


def install_http(app: FastAPI) -> None:
    @app.middleware("http")
    async def trace(request: Request, call_next: RequestResponseEndpoint) -> Response:
        request.state.trace_id = uuid4().hex
        token = trace_id.set(request.state.trace_id)
        try:
            response = await call_next(request)
            response.headers["X-Trace-Id"] = request.state.trace_id
            return response
        finally:
            trace_id.reset(token)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> Response:
        code = exc.code if isinstance(exc, Problem) else exc.status_code * 100
        return failure(request, exc.status_code, code, exc.detail, headers=exc.headers)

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
        status: {"model": Result[list[Issue]] if status == 422 else Result[None]}
        for status in statuses
    }
