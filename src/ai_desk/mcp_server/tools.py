"""The five tools. None takes SQL, a table, a column or a company from the caller."""

import datetime as dt
import logging
from collections.abc import Sequence
from typing import Annotated, Any, Literal, get_args
from uuid import UUID

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field
from sqlalchemy import RowMapping, func, select

from ai_desk.mcp_server.db import Query, TenantReader, customers, jobs

logger = logging.getLogger(__name__)

# Where the endpoint puts the company of the caller's token, in the ASGI scope of the request.
TENANT_SCOPE_KEY = "ai_desk.mcp_tenant"
UNAVAILABLE = "The data cannot be read right now. Try again later."
ID_PATTERN = r"^[a-z]{1,8}_[0-9]{1,6}$"

Status = Literal["scheduled", "in_progress", "done"]
Category = Literal["plumbing", "electrical", "cleaning", "appliance_repair"]

# strict: a limit sent as text or with a fraction is refused, not converted.
JobLimit = Annotated[int, Field(ge=1, le=50, strict=True, description="Most jobs to return")]
CustomerLimit = Annotated[
    int, Field(ge=1, le=25, strict=True, description="Most customers to return")
]
NamePart = Annotated[
    str,
    Field(
        min_length=1,
        max_length=80,
        # PostgreSQL takes no NUL in a text.
        pattern=r"^[^\x00]*$",
        description="Part of the name, in any case",
    ),
]
JobId = Annotated[str, Field(pattern=ID_PATTERN, description="Job id, such as job_001")]
CustomerId = Annotated[str, Field(pattern=ID_PATTERN, description="Customer id, such as cus_001")]


class Job(BaseModel):
    id: str
    customer_id: str
    category: Category
    status: Status
    scheduled_for: dt.date
    description: str


class JobDetail(Job):
    customer_name: str
    customer_town: str | None


class Customer(BaseModel):
    id: str
    name: str
    email_masked: str
    phone_masked: str
    town: str | None
    open_jobs: int


class JobList(BaseModel):
    jobs: list[Job]


class CustomerList(BaseModel):
    customers: list[Customer]


def _absent(value: object) -> bool:
    return value is None


class JobLookup(BaseModel):
    found: bool
    job: JobDetail | None = Field(default=None, exclude_if=_absent)


class CustomerLookup(BaseModel):
    found: bool
    customer: Customer | None = Field(default=None, exclude_if=_absent)
    jobs: list[Job] | None = Field(default=None, exclude_if=_absent)


class StatusCounts(BaseModel):
    scheduled: int
    in_progress: int
    done: int


class CategoryCounts(BaseModel):
    plumbing: int
    electrical: int
    cleaning: int
    appliance_repair: int


class Summary(BaseModel):
    total: int
    by_status: StatusCounts
    by_category: CategoryCounts


def list_jobs_statement(status: Status | None, category: Category | None, limit: int) -> Query:
    statement = select(jobs).order_by(jobs.c.scheduled_for, jobs.c.id).limit(limit)
    if status is not None:
        statement = statement.where(jobs.c.status == status)
    if category is not None:
        statement = statement.where(jobs.c.category == category)
    return statement


def get_job_statement(job_id: str) -> Query:
    return (
        select(
            jobs,
            customers.c.name.label("customer_name"),
            customers.c.town.label("customer_town"),
        )
        .join_from(jobs, customers, jobs.c.customer_id == customers.c.id)
        .where(jobs.c.id == job_id)
    )


def find_customers_statement(name_contains: str, limit: int) -> Query:
    return (
        select(customers)
        # autoescape: %, _ and the escape character stand for themselves.
        .where(customers.c.name.icontains(name_contains, autoescape=True))
        .order_by(customers.c.name, customers.c.id)
        .limit(limit)
    )


def get_customer_statement(customer_id: str) -> Query:
    """The customer's row, once per job of theirs; once with empty job columns if there is none."""
    return (
        select(customers, *[column.label(f"job_{column.name}") for column in jobs.c])
        .outerjoin_from(customers, jobs, jobs.c.customer_id == customers.c.id)
        .where(customers.c.id == customer_id)
        .order_by(jobs.c.scheduled_for, jobs.c.id)
    )


def summary_statement() -> Query:
    return select(jobs.c.status, jobs.c.category, func.count().label("number")).group_by(
        jobs.c.status, jobs.c.category
    )


def _summary(rows: Sequence[RowMapping]) -> Summary:
    by_status = dict.fromkeys(get_args(Status), 0)
    by_category = dict.fromkeys(get_args(Category), 0)
    for row in rows:
        by_status[row["status"]] += row["number"]
        by_category[row["category"]] += row["number"]
    return Summary(
        total=sum(by_status.values()),
        by_status=StatusCounts.model_validate(by_status),
        by_category=CategoryCounts.model_validate(by_category),
    )


def register(server: MCPServer[Any], reader: TenantReader) -> None:
    async def read(ctx: Context[Any, Any], statement: Query) -> Sequence[RowMapping]:
        tenant: UUID = ctx.request_context.request.scope[TENANT_SCOPE_KEY]  # pyright: ignore[reportOptionalMemberAccess]
        try:
            return await reader.run(tenant, statement)
        except Exception as error:
            # Whatever went wrong, the caller learns the same and the log gets no details.
            logger.warning("MCP tool failed: %s", type(error).__name__)
            raise ToolError(UNAVAILABLE) from None

    read_only = ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )

    @server.tool(annotations=read_only)
    async def list_jobs(
        ctx: Context[Any, Any],
        status: Status | None = None,
        category: Category | None = None,
        limit: JobLimit = 20,
    ) -> JobList:
        """List your company's jobs, earliest date first, optionally of one status or category."""
        rows = await read(ctx, list_jobs_statement(status, category, limit))
        return JobList(jobs=[Job.model_validate(dict(row)) for row in rows])

    @server.tool(annotations=read_only)
    async def get_job(ctx: Context[Any, Any], job_id: JobId) -> JobLookup:
        """One of your company's jobs by id, with the customer's name and town."""
        rows = await read(ctx, get_job_statement(job_id))
        if not rows:
            return JobLookup(found=False)
        return JobLookup(found=True, job=JobDetail.model_validate(dict(rows[0])))

    @server.tool(annotations=read_only)
    async def find_customers(
        ctx: Context[Any, Any], name_contains: NamePart, limit: CustomerLimit = 10
    ) -> CustomerList:
        """Find your company's customers by part of their name. Contact details are masked."""
        rows = await read(ctx, find_customers_statement(name_contains, limit))
        return CustomerList(customers=[Customer.model_validate(dict(row)) for row in rows])

    @server.tool(annotations=read_only)
    async def get_customer(ctx: Context[Any, Any], customer_id: CustomerId) -> CustomerLookup:
        """One of your company's customers by id, contact details masked, with their jobs."""
        rows = await read(ctx, get_customer_statement(customer_id))
        if not rows:
            return CustomerLookup(found=False)
        theirs = [
            Job.model_validate({column.name: row[f"job_{column.name}"] for column in jobs.c})
            for row in rows
            if row["job_id"] is not None
        ]
        return CustomerLookup(
            found=True, customer=Customer.model_validate(dict(rows[0])), jobs=theirs
        )

    @server.tool(annotations=read_only)
    async def jobs_summary(ctx: Context[Any, Any]) -> Summary:
        """How many jobs your company has, by status and by category."""
        return _summary(await read(ctx, summary_statement()))
