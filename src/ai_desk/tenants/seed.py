"""Puts the two fictional companies, with their customers and jobs, into the database."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import Engine, delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ai_desk.models import Customer, Job, Tenant
from ai_desk.tenants.constants import FIXWELL_ID, FIXWELL_SLUG, HARBOURSIDE_ID, HARBOURSIDE_SLUG
from ai_desk.triage import directory


@dataclass(frozen=True)
class _Source:
    id: UUID
    slug: str
    name: str
    # Fixwell's is the directory that triage looks customers up in.
    path: Path


SOURCES = (
    _Source(FIXWELL_ID, FIXWELL_SLUG, "Fixwell Home Services", directory.DIRECTORY_PATH),
    _Source(
        HARBOURSIDE_ID,
        HARBOURSIDE_SLUG,
        "Harbourside Lettings",
        directory.DIRECTORY_PATH.with_name("tenant_harbourside.json"),
    ),
)


class _Records(BaseModel):
    customers: list[directory.Customer]
    jobs: list[directory.Job]


@dataclass(frozen=True)
class Seeded:
    tenants: int
    customers: int
    jobs: int


def town_of(address: str) -> str:
    """The part after the last comma. Refuses one that would show a street as the town."""
    _, comma, last = address.rpartition(",")
    town = last.strip()
    if not comma or not town or any(character.isdigit() for character in town):
        raise ValueError("a fixture address must end with a comma and the town")
    return town


def _upsert(session: Session, model: type[Tenant | Customer | Job], rows: list[Any]) -> None:
    statement = insert(model).values(rows)
    updated: dict[str, Any] = {name: statement.excluded[name] for name in rows[0] if name != "id"}
    session.execute(statement.on_conflict_do_update(index_elements=[model.id], set_=updated))


def seed(engine: Engine, *, reset: bool = False) -> Seeded:
    """Adds the fixture rows, and puts those that are there back to the fixture values.

    Removes nothing, unless `reset`: then both tenants go first, with all that is theirs.
    """
    tenants: list[dict[str, Any]] = []
    customers: list[dict[str, Any]] = []
    jobs: list[dict[str, Any]] = []
    for source in SOURCES:
        records = _Records.model_validate(json.loads(source.path.read_text(encoding="utf-8")))
        tenants.append({"id": source.id, "slug": source.slug, "name": source.name})
        customers += [
            c.model_dump() | {"tenant_id": source.id, "town": town_of(c.address)}
            for c in records.customers
        ]
        jobs += [j.model_dump() | {"tenant_id": source.id} for j in records.jobs]

    with Session(engine) as session:
        if reset:
            session.execute(delete(Tenant).where(Tenant.id.in_([s.id for s in SOURCES])))
        _upsert(session, Tenant, tenants)
        _upsert(session, Customer, customers)
        _upsert(session, Job, jobs)
        session.commit()
    return Seeded(len(tenants), len(customers), len(jobs))
