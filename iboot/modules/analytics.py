"""Compile typed plans against permission-scoped SQLAlchemy projections."""

import operator
import re
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from sqlalchemy import Date, DateTime, Integer, Numeric, String, func, select, true
from sqlalchemy.sql.selectable import Subquery

from iboot.core.config import Settings, hidden_permissions
from iboot.core.errors import Error
from iboot.core.http import Problem
from iboot.models import (
    Audit,
    Catalog,
    Grant,
    Job,
    LoginSession,
    Membership,
    Role,
    Rule,
    Run,
    Upload,
    User,
)

from .business import Resource
from .catalog import Kind
from .data_scope import visibility
from .files import visible_files


class Join(BaseModel, extra="forbid"):
    source: str
    left: str
    right: str
    kind: Literal["inner", "left"] = "inner"


class Condition(BaseModel, extra="forbid"):
    field: str
    op: Literal["eq", "ne", "gt", "lt", "ge", "le", "contains", "starts"] = "eq"
    value: str | int | float | bool | None


class Metric(BaseModel, extra="forbid"):
    function: Literal["count", "distinct", "avg", "sum", "min", "max", "percent"]
    field: str = "*"
    condition: Condition | None = None


class Plan(BaseModel, extra="forbid"):
    source: str
    joins: list[Join] = Field(default_factory=list, max_length=4)
    filters: list[Condition] = Field(default_factory=list, max_length=12)
    group: str | list[str] = Field(default_factory=list)
    fields: list[str] = Field(default_factory=list, max_length=24)
    metrics: dict[str, Metric] = Field(default_factory=dict, max_length=8)
    having: list[Condition] = Field(default_factory=list, max_length=8)
    order: str | None = None
    descending: bool = True
    limit: int | None = Field(None, ge=1, le=2147483647)
    # 0.2.0 single-measure plans.
    metric: Literal["count", "distinct", "avg", "sum", "min", "max"] = "count"
    field: str = "id"


def sources(
    settings: Settings,
    grants: set[str],
    resources: dict[str, Resource],
    admin: bool,
    user_id: int | None = None,
    department_id: int | None = None,
) -> dict[str, Subquery]:
    tables: dict[str, Subquery] = {}

    def add(name: str, query: Any, permission: str = "") -> None:
        if (permission or name) + ":read" in grants:
            if name in tables:
                raise ValueError(f"Duplicate source: {name}")
            tables[name] = query.subquery(name)

    add(
        "users",
        select(
            User.id,
            User.username,
            User.role,
            User.enabled,
            User.department_id,
            User.post_id,
            User.suspended_until,
        ),
    )
    add("memberships", select(Membership.user_id, Membership.role), "users")
    add(
        "roles",
        select(Role.name, Role.display_name, Role.enabled, Role.position).where(
            true() if admin else Role.name != "admin"
        ),
    )
    add(
        "grants",
        select(Grant.role, Grant.permission).where(
            true() if admin else Grant.role != "admin",
            Grant.permission.not_in(hidden_permissions(settings)),
        ),
        "roles",
    )
    add(
        "sessions",
        select(LoginSession.id, LoginSession.user_id, User.username, LoginSession.expires_at)
        .join(User)
        .where(LoginSession.expires_at > func.now()),
    )
    add(
        "audit",
        select(
            Audit.id,
            Audit.username,
            Audit.action,
            Audit.module,
            Audit.operation,
            Audit.status,
            Audit.created,
            Audit.trace,
        ),
    )
    add(
        "login",
        select(Audit.id, Audit.username, Audit.status, Audit.created, Audit.ip).where(
            Audit.action == "POST /api/auth/login"
        ),
    )
    add("jobs", select(Job.name, Job.cron, Job.description, Job.enabled))
    add("runs", select(Run.id, Run.name, Run.started, Run.success), "jobs")
    if settings.upload:
        add(
            "files",
            select(Upload.id, Upload.name, Upload.owner, Upload.size).where(
                visible_files(admin, user_id)
            ),
        )
    if settings.rules:
        add("rules", select(Rule.id, Rule.mode, Rule.requests, Rule.seconds, Rule.enabled))
    if settings.products:
        from .product_model import Product

        add("product", select(Product.id, Product.name, Product.sku, Product.price))
    for kind in Kind:
        if kind == Kind.menus and not admin:
            continue
        columns = [
            Catalog.id,
            Catalog.code,
            Catalog.name,
            Catalog.parent_id,
            Catalog.enabled,
            Catalog.position,
        ]
        if kind in {Kind.entries, Kind.notices}:
            columns.append(Catalog.value)
        add(kind.value, select(*columns).where(Catalog.kind == kind.value))
    for name, resource in resources.items():
        table = resource.table
        visible = resource.fields
        query = select(
            table.c.id,
            *(table.c[k] for k in visible),
        )
        condition = visibility(resource, user_id, department_id)
        query = query.where(condition)
        add(name, query)
        child = resource.detail
        if child is not None:
            child_query = select(
                child.c.id,
                child.c[resource.foreign],
                *(child.c[k] for k in resource.detail_fields),
            )
            parents = select(table.c.id).where(condition)
            child_query = child_query.where(child.c[resource.foreign].in_(parents))
            add(
                name + "_details",
                child_query,
                name,
            )
    return tables


def invalid() -> Problem:
    return Problem(Error.INVALID_QUERY, "Invalid source, field or operation")


def predicate(column: Any, condition: Condition, question: str | None = None) -> Any:
    op = condition.op
    if condition.value is None:
        if op not in {"eq", "ne"}:
            raise invalid()
        return column.is_(None) if op == "eq" else column.is_not(None)
    try:
        value = TypeAdapter(column.type.python_type).validate_python(condition.value)
    except (ValidationError, NotImplementedError) as exc:
        raise invalid() from exc
    if (
        isinstance(value, str)
        and question is not None
        and value not in question
        and value not in {"0", "1", "成功", "失败", "POST /api/auth/login"}
        and not re.fullmatch(r"[0-9]{4}(-[0-9]{2}){0,2}", value)
    ):
        raise invalid()
    if question is not None:
        if isinstance(value, bool):
            terms = (
                ("true", "启用", "成功", "是", "1")
                if value
                else ("false", "禁用", "停用", "失败", "否", "0")
            )
            if not any(term in question.lower() for term in terms):
                raise invalid()
        elif isinstance(value, (int, float, Decimal)):
            numbers = re.findall(r"-?[0-9]+(?:\.[0-9]+)?", question)
            status = column.name == "status" and getattr(column.table, "name", None) in {
                "audit",
                "login",
            }
            mapped = status and (
                ("失败" in question and value == 400 and op == "ge")
                or ("成功" in question and value == 200 and op == "eq")
            )
            if not mapped and not any(Decimal(n) == Decimal(str(value)) for n in numbers):
                raise invalid()
    if op in {"contains", "starts"}:
        if not isinstance(column.type, String):
            raise invalid()
        return (
            column.icontains(value, autoescape=True)
            if op == "contains"
            else column.istartswith(value, autoescape=True)
        )
    if isinstance(value, bool) and op not in {"eq", "ne"}:
        raise invalid()
    return getattr(operator, op)(column, value)


def relations(tables: dict[str, Subquery], resources: dict[str, Resource]) -> set[tuple[str, str]]:
    links = {
        ("audit.username", "users.username"),
        ("login.username", "users.username"),
        ("files.owner", "users.username"),
        ("users.department_id", "departments.id"),
        ("users.post_id", "posts.id"),
        ("entries.parent_id", "dictionaries.id"),
        ("runs.name", "jobs.name"),
    }
    for name, resource in resources.items():
        if resource.detail is not None:
            links.add((name + ".id", name + "_details." + resource.foreign))
    for name, table in tables.items():
        for col in table.c:
            for fk in col.foreign_keys:
                target = fk.target_fullname
                if target.startswith("catalog."):
                    continue
                links.add((name + "." + col.name, target))
    return {(a, b) for a, b in links if all(k.partition(".")[0] in tables for k in (a, b))}


def compile_plan(
    plan: Plan,
    tables: dict[str, Subquery],
    question: str | None = None,
    links: set[tuple[str, str]] | None = None,
) -> Any:
    if plan.source not in tables:
        raise invalid()
    root = tables[plan.source]
    active = {plan.source: root}
    relation: Any = root

    def column(key: str) -> Any:
        table, _, field = key.rpartition(".")
        source = active.get(table or plan.source)
        if source is None or field not in source.c:
            raise invalid()
        return source.c[field]

    allowed = links if links is not None else relations(tables, {})
    for join in plan.joins:
        left = column(join.left)
        if join.source in active or join.source not in tables:
            raise invalid()
        other = tables[join.source]
        active[join.source] = other
        right = column(join.right)
        if right.table is not other or left.type.python_type != right.type.python_type:
            raise invalid()
        pair = (left.table.name + "." + left.name, right.table.name + "." + right.name)
        if pair not in allowed and pair[::-1] not in allowed:
            raise invalid()
        relation = relation.join(other, left == right, isouter=join.kind == "left")

    def dimension(key: str) -> Any:
        unit, sep, name = key.partition(":")
        if not sep:
            return column(key)
        col = column(name)
        if unit not in {"year", "month", "day"} or not isinstance(col.type, (DateTime, Date)):
            raise invalid()
        return func.date_trunc(unit, col)

    def aggregate(metric: Metric) -> Any:
        fn = metric.function
        if fn == "percent":
            if not metric.condition:
                raise invalid()
            cond = predicate(column(metric.condition.field), metric.condition, question)
            return (100 * func.count().filter(cond) / func.nullif(func.count(), 0)).cast(
                Numeric(10, 4)
            )
        col: Any = column(metric.field) if metric.field != "*" else None
        if fn != "count" and col is None:
            raise invalid()
        if fn in {"min", "max"} and not isinstance(
            col.type, (Integer, Numeric, Date, DateTime, String)
        ):
            raise invalid()
        if fn in {"avg", "sum"} and not isinstance(col.type, (Integer, Numeric)):
            raise invalid()
        result = func.count(col.distinct()) if fn == "distinct" else getattr(func, fn)(col)
        if metric.condition:
            result = result.filter(
                predicate(column(metric.condition.field), metric.condition, question)
            )
        return result.cast(Numeric) if fn == "avg" else result

    groups = (
        {"group": dimension(plan.group)}
        if isinstance(plan.group, str)
        else {k: dimension(k) for k in plan.group}
    )
    metrics = plan.metrics
    if plan.fields:
        if groups or metrics or plan.having:
            raise invalid()
        result = {k: column(k) for k in plan.fields}
    else:
        if not metrics:
            metrics = {"value": Metric(function=plan.metric, field=plan.field)}
        if groups.keys() & metrics.keys() or any(
            not k.isidentifier() or len(k.encode()) > 63 for k in metrics
        ):
            raise invalid()
        result = {**groups, **{k: aggregate(m) for k, m in metrics.items()}}
    if any(len(k.encode()) > 63 for k in result):
        raise invalid()
    query = select(*(v.label(k) for k, v in result.items())).select_from(relation)
    for cond in plan.filters:
        query = query.where(predicate(column(cond.field), cond, question))
    query = query.group_by(*groups.values())
    for cond in plan.having:
        if cond.field not in result:
            raise invalid()
        query = query.having(predicate(result[cond.field], cond, question))
    order = plan.order or next(iter(metrics or result))
    sort = column(order) if plan.fields and order not in result else result.get(order)
    if sort is None:
        raise invalid()
    return query.order_by(
        (sort.desc() if plan.descending else sort.asc()).nulls_last(), *result.values()
    ).limit(plan.limit)
