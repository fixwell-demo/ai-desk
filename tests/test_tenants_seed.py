import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from conftest import ALEMBIC_INI
from sqlalchemy import Engine, create_engine, select
from sqlalchemy.orm import Session

from ai_desk.models import Customer, Job, Tenant
from ai_desk.tenants.__main__ import main
from ai_desk.tenants.constants import FIXWELL_ID, HARBOURSIDE_ID
from ai_desk.tenants.seed import seed

pytestmark = pytest.mark.integration

DATA = Path(__file__).resolve().parents[1] / "src" / "ai_desk" / "data"


@pytest.fixture
def engine(database_url: str) -> Any:
    command.upgrade(Config(ALEMBIC_INI), "head")
    engine = create_engine(database_url)
    seed(engine, reset=True)
    yield engine
    engine.dispose()


def fixture(name: str) -> dict[str, list[dict[str, str]]]:
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def rows(engine: Engine, model: type[Customer] | type[Job], tenant: UUID) -> list[dict[str, str]]:
    """The tenant's rows as the fixtures write them."""
    # The town is derived from the address, and tested as such.
    skipped = {"tenant_id", "town", "created_at"}
    with Session(engine) as session:
        query = select(model).where(model.tenant_id == tenant).order_by(model.id)
        return [
            {
                column.key: str(getattr(row, column.key))
                for column in model.__table__.columns
                if column.key not in skipped
            }
            for row in session.scalars(query)
        ]


def test_two_tenants_with_fixed_ids(engine: Engine) -> None:
    with Session(engine) as session:
        query = select(Tenant).where(Tenant.id.in_([FIXWELL_ID, HARBOURSIDE_ID]))
        tenants = {t.id: (t.slug, t.name) for t in session.scalars(query)}

    assert tenants == {
        UUID("6f9b0d2e-4c1a-4b7e-9a51-2d8c5e0f1a01"): ("fixwell", "Fixwell Home Services"),
        UUID("6f9b0d2e-4c1a-4b7e-9a51-2d8c5e0f1a02"): ("harbourside", "Harbourside Lettings"),
    }


def test_fixwell_rows_equal_the_directory(engine: Engine) -> None:
    directory = fixture("directory.json")

    assert rows(engine, Customer, FIXWELL_ID) == directory["customers"]
    assert rows(engine, Job, FIXWELL_ID) == directory["jobs"]


def test_every_customer_has_the_town_of_their_address(engine: Engine) -> None:
    with Session(engine) as session:
        query = select(Customer).where(Customer.tenant_id.in_([FIXWELL_ID, HARBOURSIDE_ID]))
        towns = {customer.town for customer in session.scalars(query)}

    assert towns == {"Northbay"}


def test_harbourside_has_its_own_customers_and_jobs(engine: Engine) -> None:
    ours, theirs = fixture("directory.json"), fixture("tenant_harbourside.json")

    assert rows(engine, Customer, HARBOURSIDE_ID) == theirs["customers"]
    assert rows(engine, Job, HARBOURSIDE_ID) == theirs["jobs"]
    assert (len(theirs["customers"]), len(theirs["jobs"])) == (4, 6)
    for field in ("id", "name", "email", "phone"):
        assert not {c[field] for c in ours["customers"]} & {c[field] for c in theirs["customers"]}
    assert not {j["id"] for j in ours["jobs"]} & {j["id"] for j in theirs["jobs"]}
    for customer in theirs["customers"]:
        assert customer["email"].endswith("@example.com")
        assert customer["phone"].startswith("555-01")
        assert customer["address"].endswith(", Northbay")


def test_seed_is_idempotent_and_restores_the_fixture_values(engine: Engine) -> None:
    before = rows(engine, Customer, FIXWELL_ID), rows(engine, Job, FIXWELL_ID)
    with Session(engine) as session:
        session.get_one(Customer, "cus_001").name = "Scribbled Over"
        session.get_one(Job, "job_001").status = "done"
        session.commit()

    seed(engine)

    assert (rows(engine, Customer, FIXWELL_ID), rows(engine, Job, FIXWELL_ID)) == before


def test_only_reset_deletes(engine: Engine) -> None:
    with Session(engine) as session:
        session.add(
            Customer(
                id="cus_extra",
                tenant_id=FIXWELL_ID,
                name="Extra Person",
                email="extra@example.com",
                phone="555-0199",
                address="1 Spare Street, Northbay",
                town="Northbay",
            )
        )
        session.commit()

    seed(engine)
    assert len(rows(engine, Customer, FIXWELL_ID)) == 7

    seed(engine, reset=True)
    assert len(rows(engine, Customer, FIXWELL_ID)) == 6


@pytest.mark.parametrize("arguments", [["seed"], ["seed", "--reset"]])
def test_the_seed_command(
    engine: Engine, capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    main(arguments)

    assert "10 customers and 14 jobs" in capsys.readouterr().out
    assert len(rows(engine, Job, HARBOURSIDE_ID)) == 6
