"""Only questions and authorized schema descriptions leave the server."""

import asyncio
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, HttpUrl, SecretStr
from sqlalchemy import func, select
from sqlalchemy.exc import DataError
from sqlalchemy.sql.selectable import Subquery

from iboot.core.database import Database, Session
from iboot.core.errors import Error
from iboot.core.http import Problem, Result

from .analytics import Plan, compile_plan, invalid, relations, sources
from .auth import RESERVED, Bearer, Current, current_user, permissions, require

router = APIRouter(
    prefix="/assistant", tags=["Assistant"], dependencies=[require("assistant:read")]
)


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=1500)
    history: list[Annotated[str, Field(max_length=1500)]] = Field(
        default_factory=list, max_length=3
    )
    key: SecretStr | None = None


class Answer(BaseModel):
    plan: Plan
    rows: list[dict[str, Any]]
    total: int


class Citation(BaseModel):
    url: HttpUrl
    title: str


class SearchResult(BaseModel):
    text: str
    citations: list[Citation] = Field(min_length=1)


async def model(
    request: Request, body: Question, payload: dict[str, Any], *, web: bool = False
) -> Any:
    settings = request.app.state.db.settings
    url = settings.assistant_url
    if web:
        url = settings.search_url or url.removesuffix("/chat/completions") + "/responses"
    key = body.key or settings.assistant_key
    try:
        async with asyncio.timeout(settings.analysis_timeout), request.app.state.model_slots:
            response = await request.app.state.flow.outbound(
                "POST",
                url,
                headers={"Authorization": "Bearer " + key.get_secret_value()} if key else {},
                json={"model": settings.assistant_model, **payload},
            )
    except TimeoutError as exc:
        raise Problem(Error.MODEL_UNAVAILABLE, "Model time budget exceeded") from exc
    response.raise_for_status()
    return response.json()


@router.post("/search")
async def search(body: Question, request: Request, session: Session) -> Result[SearchResult]:
    await session.close()
    try:
        data = await model(
            request, body, {"tools": [{"type": "web_search"}], "input": body.question}, web=True
        )
        output = data["output"]
        if not any(o["type"] == "web_search_call" and o["status"] == "completed" for o in output):
            raise ValueError
        parts = [
            p
            for o in output
            if o["type"] == "message"
            for p in o["content"]
            if p["type"] == "output_text"
        ]
        citations = [
            Citation(url=a["url"], title=a["title"])
            for p in parts
            for a in p["annotations"]
            if a["type"] == "url_citation"
        ]
        return Result(
            data=SearchResult(text="\n".join(p["text"] for p in parts), citations=citations)
        )
    except (KeyError, ValueError, TypeError, httpx.HTTPError) as exc:
        raise Problem(
            Error.MODEL_FAILURE, "Search requires a completed search and citations"
        ) from exc


async def scope(request: Request, user: Current, session: Session) -> dict[str, Subquery]:
    db: Database = request.app.state.db
    grants = set(await session.scalars(permissions(user)))
    if "assistant:read" not in grants:
        raise Problem(Error.FORBIDDEN, "Permission denied")
    tables = sources(
        db.settings,
        grants,
        request.app.state.resources,
        user.role == "admin",
        user.id,
        user.department_id,
    )
    for name, (permission, projection) in request.app.state.analytics.items():
        if permission in grants and (permission not in RESERVED or user.role == "admin"):
            if name in tables:
                raise ValueError(f"Duplicate source: {name}")
            tables[name] = projection(user).subquery(name)
    if not tables:
        raise Problem(Error.FORBIDDEN, "No readable sources")
    return tables


async def answer(
    body: Question | Plan,
    user: Current,
    request: Request,
    session: Session,
    page: int,
    bearer: Bearer,
) -> Answer:
    db: Database = request.app.state.db
    tables = await scope(request, user, session)
    await session.close()
    resources = request.app.state.resources
    if isinstance(body, Question):
        catalog = {k: {c.name: str(c.type) for c in v.c} for k, v in tables.items()}
        titles = {
            name: {
                key: field.title
                for key, field in resource.spec.fields.items()
                if key in catalog[name]
            }
            for name, resource in resources.items()
            if name in catalog
        }
        prompt = f"""Return only JSON matching {Plan.model_json_schema()}. Sources: {catalog}. Field labels: {titles}. Allowed pairs: {sorted(relations(tables, resources))}.
Use source.field, including join.right. Use only numbers and text from the question in filters. For detail rows use fields.
For aggregates use group (optionally year:, month:, day: prefix), metrics keyed by output name,
count field * for row count, percent with condition for percentages. Use output names for order and having.
For 登录失败 use login.status >= 400; for 登录成功 use login.status = 200. Login events have audit.action POST /api/auth/login. Do not use SQL."""
        messages = [{"role": "system", "content": prompt}] + [
            {"role": "user", "content": q} for q in [*body.history, body.question]
        ]
        try:
            data = await model(
                request, body, {"messages": messages, "response_format": {"type": "json_object"}}
            )
            plan = Plan.model_validate_json(data["choices"][0]["message"]["content"])
        except (ValueError, KeyError, IndexError, TypeError, httpx.HTTPError) as exc:
            raise Problem(Error.MODEL_FAILURE, "Model did not return a valid query plan") from exc
        user = await current_user(request, session, bearer)
        tables = await scope(request, user, session)
        await session.close()
    else:
        plan = body
    query = compile_plan(
        plan,
        tables,
        " ".join([*body.history, body.question]) if isinstance(body, Question) else None,
        relations(tables, resources),
    )
    offset = (page - 1) * 10
    size = min(10, max(0, plan.limit - offset)) if plan.limit else 10
    try:
        async with (
            asyncio.timeout(db.settings.analysis_timeout),
            request.app.state.analysis_slots,
            db.sessions() as reader,
        ):
            statement = query.add_columns(func.count().over()).offset(offset).limit(size)
            rows = (await reader.execute(statement)).all()
            if rows:
                total = rows[0][-1]
                if plan.limit:
                    total = min(total, plan.limit)
            elif offset:
                total = await reader.scalar(
                    select(func.count()).select_from(query.order_by(None).subquery())
                )
            else:
                total = 0
            keys = list(query.selected_columns.keys())
            return Answer(
                plan=plan,
                total=total,
                rows=[
                    {
                        k: str(v) if isinstance(v, int) and abs(v) > 2**53 - 1 else v
                        for k, v in zip(keys, row[:-1], strict=True)
                    }
                    for row in rows
                ],
            )
    except TimeoutError as exc:
        raise Problem(Error.MODEL_UNAVAILABLE, "Analysis time budget exceeded") from exc
    except DataError as exc:
        raise invalid() from exc


@router.post("/query")
async def query(
    body: Question | Plan,
    user: Current,
    request: Request,
    session: Session,
    bearer: Bearer,
    page: Annotated[int, Field(ge=1, le=2147483647)] = 1,
) -> Result[Answer]:
    return Result(data=await answer(body, user, request, session, page, bearer))


@router.post("")
async def ask(
    body: Question, user: Current, request: Request, session: Session, bearer: Bearer
) -> Result[list[dict[str, Any]]]:
    return Result(data=(await answer(body, user, request, session, 1, bearer)).rows)
