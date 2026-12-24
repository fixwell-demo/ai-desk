"""Signed requests as the neighbouring services make them, and made-up events to send."""

import hashlib
import hmac
import json
import time
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient

SECRETS = {
    "automation": "test-secret-not-real-automation-000000",
    "ops-app": "test-secret-not-real-ops-app-000000000",
}


def signature(secret: str, timestamp: str, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return f"sha256={mac.hexdigest()}"


def headers(client: str, body: bytes, *, timestamp: int | None = None) -> dict[str, str]:
    sent = str(int(time.time()) if timestamp is None else timestamp)
    return {
        "Content-Type": "application/json",
        "X-Fixwell-Client": client,
        "X-Fixwell-Timestamp": sent,
        "X-Fixwell-Signature": signature(SECRETS[client], sent, body),
    }


def signed_post(client: TestClient, path: str, payload: object, *, by: str = "ops-app") -> Any:
    body = json.dumps(payload).encode()
    return client.post(path, content=body, headers=headers(by, body))


def signed_get(client: TestClient, path: str, *, by: str = "ops-app", **kwargs: Any) -> Any:
    return client.get(path, headers=headers(by, b""), **kwargs)


def event(**data: Any) -> dict[str, Any]:
    return {
        "id": str(uuid4()),
        "type": "inquiry.created",
        "version": 1,
        "occurred_at": "2026-12-24T09:30:00Z",
        "source": "website",
        "data": {
            "inquiry_id": 41,
            "name": "Wilma Brackenridge",
            "email": "wilma.brackenridge@example.com",
            "phone": "555-0171",
            "service": "cleaning",
            "message": "Could you quote a move-out clean for a two-bedroom flat next month?",
            "preferred_date": "2027-01-12",
            "postcode": "NB4 7QT",
            "consent": True,
        }
        | data,
    }
