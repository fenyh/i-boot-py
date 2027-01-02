"""Only questions and authorized schema descriptions leave the server."""

from typing import Any

import httpx
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, HttpUrl, SecretStr
from sqlalchemy import func, select
from sqlalchemy.exc import DataError

from iboot.core.database import Database, Session
from iboot.core.errors import Error
from iboot.core.http import Problem, Result

from .analytics import Plan, compile_plan, invalid, sources
from .auth import Current, permissions, require

router = APIRouter(
    prefix="/assistant", tags=["Assistant"], dependencies=[require("assistant:read")]
)


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=1500)
    history: list[str] = Field(default_factory=list, max_length=3)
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
    if not await request.app.state.flow.allowed(url):
        raise Problem(Error.RATE_LIMIT, "Outbound limit reached")
    key = body.key or settings.assistant_key
    async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
        response = await client.post(
            url,
            headers={"Authorization": "Bearer " + key.get_secret_value()} if key else {},
            json={"model": settings.assistant_model, **payload},
        )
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


async def answer(
    body: Question | Plan, user: Current, request: Request, session: Session, page: int
) -> Answer:
    db: Database = request.app.state.db
    grants = set(await session.scalars(permissions(user)))
    tables = sources(db.settings, grants, request.app.state.resources, user.role == "admin")
    for name, (permission, projection) in request.app.state.analytics.items():
        if permission in grants:
            tables[name] = projection(user).subquery(name)
    await session.close()
    if not tables:
        raise Problem(Error.FORBIDDEN, "No readable sources")
    if isinstance(body, Question):
        catalog = {k: {c.name: str(c.type) for c in v.c} for k, v in tables.items()}
        prompt = f"""Return only JSON matching {Plan.model_json_schema()}. Sources: {catalog}.
Use source.field, including join.right. Never invent text filters. For detail rows use fields.
For aggregates use group (optionally year:, month:, day: prefix), metrics keyed by output name,
count field * for row count, percent with condition for percentages. Use output names for order and having.
Login events have audit.action POST /api/auth/login. Do not use SQL."""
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
    else:
        plan = body
    query = compile_plan(
        plan,
        tables,
        " ".join([*body.history, body.question]) if isinstance(body, Question) else None,
    )
    async with db.sessions() as reader:
        try:
            total = int(
                await reader.scalar(select(func.count()).select_from(query.subquery())) or 0
            )
            offset = (page - 1) * 10
            rows = await reader.execute(query.offset(offset).limit(min(10, max(0, total - offset))))
            return Answer(plan=plan, total=total, rows=[dict(row) for row in rows.mappings()])
        except DataError as exc:
            raise invalid() from exc


@router.post("/query")
async def query(
    body: Question | Plan, user: Current, request: Request, session: Session, page: int = 1
) -> Result[Answer]:
    if page < 1:
        raise invalid()
    return Result(data=await answer(body, user, request, session, page))


@router.post("")
async def ask(
    body: Question, user: Current, request: Request, session: Session
) -> Result[list[dict[str, Any]]]:
    return Result(data=(await answer(body, user, request, session, 1)).rows)
