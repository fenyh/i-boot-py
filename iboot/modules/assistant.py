"""A model may select fields and aggregates, never supply SQL."""

from typing import Any, Literal

import httpx
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import func, select

from iboot.core.database import Database, Session
from iboot.core.errors import Error
from iboot.core.http import Problem, Result
from iboot.models import Audit, LoginSession, User

from .auth import Current, permissions, require

router = APIRouter(
    prefix="/assistant", tags=["Assistant"], dependencies=[require("assistant:read")]
)


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=1500)
    history: list[str] = Field(default_factory=list, max_length=3)
    key: SecretStr | None = None


class Plan(BaseModel, extra="forbid"):
    source: str
    group: str
    metric: Literal["count", "distinct", "avg", "sum", "min", "max"] = "count"
    field: str = "id"
    limit: int = Field(10, ge=1, le=100)


def sources(products: bool) -> dict[str, dict[str, Any]]:
    tables: dict[str, dict[str, Any]] = {
        "users": {
            "id": User.id,
            "role": User.role,
            "enabled": User.enabled,
            "department": User.department_id,
        },
        "audit": {
            "id": Audit.id,
            "action": Audit.action,
            "status": Audit.status,
            "day": func.date(Audit.created),
            "month": func.date_trunc("month", Audit.created),
        },
        "sessions": {"id": LoginSession.id, "user": LoginSession.user_id},
    }
    if products:
        from .product_model import Product

        tables["product"] = {"id": Product.id, "sku": Product.sku, "price": Product.price}
    return tables


@router.post("")
async def ask(
    body: Question, user: Current, request: Request, session: Session
) -> Result[list[dict[str, Any]]]:
    db: Database = request.app.state.db
    grants = set(await session.scalars(permissions(user)))
    tables = {k: v for k, v in sources(db.settings.products).items() if f"{k}:read" in grants}
    if not tables:
        raise Problem(Error.FORBIDDEN, "No readable sources")
    # Release the read transaction before waiting on the external model.
    await session.close()
    url = db.settings.assistant_url
    if not url:
        raise Problem(Error.MODEL_UNAVAILABLE, "Model endpoint not configured")
    if not await request.app.state.flow.allowed(url):
        raise Problem(Error.RATE_LIMIT, "Outbound limit reached")
    key = body.key or db.settings.assistant_key
    prompt = f"Return only a JSON plan matching {Plan.model_json_schema()}. Available fields: { {k: list(v) for k, v in tables.items()} }"
    messages = [{"role": "system", "content": prompt}] + [
        {"role": "user", "content": q} for q in [*body.history, body.question]
    ]
    try:
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            response = await client.post(
                url,
                headers={"Authorization": "Bearer " + key.get_secret_value()} if key else {},
                json={
                    "model": db.settings.assistant_model,
                    "messages": messages,
                    "response_format": {"type": "json_object"},
                },
            )
            response.raise_for_status()
            plan = Plan.model_validate_json(response.json()["choices"][0]["message"]["content"])
    except (ValueError, KeyError, IndexError, TypeError, httpx.HTTPError) as exc:
        raise Problem(Error.MODEL_FAILURE, "Model did not return a valid query plan") from exc
    columns = tables.get(plan.source, {})
    if (
        plan.group not in columns
        or plan.field not in columns
        or (
            plan.metric in {"sum", "avg", "min", "max"}
            and plan.field not in {"id", "price", "status"}
        )
    ):
        raise Problem(Error.INVALID_QUERY, "Unsupported query fields")
    column = columns[plan.field]
    group = columns[plan.group]
    value = (
        func.count(column.distinct())
        if plan.metric == "distinct"
        else getattr(func, plan.metric)(column)
    )
    query = (
        select(group.label("group"), value.label("value"))
        .group_by(group)
        .order_by(value.desc())
        .limit(plan.limit)
    )
    if plan.source == "sessions":
        query = query.where(LoginSession.expires_at > func.now())
    async with db.sessions() as reader:
        rows = await reader.execute(query)
        return Result(data=[dict(row) for row in rows.mappings()])
