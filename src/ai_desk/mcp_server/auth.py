"""Which company a bearer token stands for.

The token is a demo credential handed out in advance, so there is no OAuth here: the SDK's
own authorization support expects an authorization server and advertises one to clients.
"""

import hmac
from collections.abc import Mapping
from uuid import UUID

from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from ai_desk.config import Settings

# As `ai_desk.tenants.seed` has them; importing that would bring the base tables' models here.
FIXWELL_ID = UUID("6f9b0d2e-4c1a-4b7e-9a51-2d8c5e0f1a01")
HARBOURSIDE_ID = UUID("6f9b0d2e-4c1a-4b7e-9a51-2d8c5e0f1a02")


def configured_tokens(settings: Settings) -> dict[UUID, bytes]:
    pairs = (
        (FIXWELL_ID, settings.mcp_token_fixwell),
        (HARBOURSIDE_ID, settings.mcp_token_harbourside),
    )
    return {tenant: token.get_secret_value().encode() for tenant, token in pairs if token}


def tenant_of(headers: Headers, tokens: Mapping[UUID, bytes]) -> UUID | None:
    values = headers.getlist("authorization")
    if len(values) != 1:
        return None
    scheme, _, sent = values[0].partition(" ")
    if scheme.lower() != "bearer":
        return None
    # Every token is compared, so that the time taken does not tell which one came close.
    # As bytes: compare_digest raises on a str that is not ASCII.
    matches = [
        tenant
        for tenant, token in tokens.items()
        if hmac.compare_digest(token, sent.encode("latin-1"))
    ]
    return matches[0] if matches else None


def unauthorized() -> JSONResponse:
    # One answer for every failure.
    return JSONResponse({"error": "Unauthorized"}, 401, headers={"WWW-Authenticate": "Bearer"})
