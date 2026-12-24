"""Read-only lookups over customers, jobs and services."""

import json
from datetime import date
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel

DIRECTORY_PATH = Path(__file__).resolve().parents[1] / "data" / "directory.json"


class Customer(BaseModel):
    id: str
    name: str
    email: str
    phone: str
    address: str


class Job(BaseModel):
    id: str
    customer_id: str
    category: str
    status: Literal["scheduled", "in_progress", "done"]
    scheduled_for: date
    description: str


class ServiceInfo(BaseModel):
    category: str
    call_out_fee: str
    typical_price_range: str
    next_available_slot: str


class Directory(Protocol):
    def find_customer_by_email(self, email: str) -> Customer | None: ...

    def open_jobs_for(self, customer_id: str) -> list[Job]: ...

    def service_info(self, category: str) -> ServiceInfo | None: ...


class _DirectoryData(BaseModel):
    customers: list[Customer]
    jobs: list[Job]
    services: list[ServiceInfo]


class FixtureDirectory:
    def __init__(self, path: Path = DIRECTORY_PATH) -> None:
        data = _DirectoryData.model_validate(json.loads(path.read_text(encoding="utf-8")))
        self._customers = {customer.email.casefold(): customer for customer in data.customers}
        self._jobs = data.jobs
        self._services = {service.category: service for service in data.services}

    def find_customer_by_email(self, email: str) -> Customer | None:
        return self._customers.get(email.strip().casefold())

    def open_jobs_for(self, customer_id: str) -> list[Job]:
        return [
            job for job in self._jobs if job.customer_id == customer_id and job.status != "done"
        ]

    def service_info(self, category: str) -> ServiceInfo | None:
        return self._services.get(category)
