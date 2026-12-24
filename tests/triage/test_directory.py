import json
import re

from ai_desk.triage.directory import DIRECTORY_PATH, FixtureDirectory

CATEGORIES = ["plumbing", "electrical", "cleaning", "appliance_repair"]


def test_fixture_data_is_fictional_and_consistent() -> None:
    data = json.loads(DIRECTORY_PATH.read_text(encoding="utf-8"))
    ids = [customer["id"] for customer in data["customers"]]

    assert ids == [f"cus_{number:03d}" for number in range(1, 7)]
    for customer in data["customers"]:
        assert customer["email"].endswith("@example.com")
        assert re.fullmatch(r"555-01\d\d", customer["phone"])
        assert "Northbay" in customer["address"]
    assert len(data["jobs"]) == 8
    assert {job["customer_id"] for job in data["jobs"]} <= set(ids)
    assert [service["category"] for service in data["services"]] == CATEGORIES


def test_email_match_ignores_case() -> None:
    customer = FixtureDirectory().find_customer_by_email("  Odile.Harrant@EXAMPLE.com ")

    assert customer is not None
    assert customer.id == "cus_002"


def test_unknown_email() -> None:
    assert FixtureDirectory().find_customer_by_email("nobody@example.com") is None


def test_open_jobs_exclude_done() -> None:
    directory = FixtureDirectory()
    jobs = directory.open_jobs_for("cus_002")

    assert [job.id for job in jobs] == ["job_002"]
    assert all(job.status != "done" for job in jobs)
    assert directory.open_jobs_for("cus_999") == []


def test_service_info() -> None:
    directory = FixtureDirectory()

    for category in CATEGORIES:
        info = directory.service_info(category)
        assert info is not None
        assert info.category == category
    assert directory.service_info("billing") is None
