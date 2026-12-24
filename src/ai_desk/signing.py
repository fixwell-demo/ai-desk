"""Verifies requests signed by the neighbouring services, as contracts/README.md describes."""

import hashlib
import hmac
import logging
import re
from dataclasses import dataclass
from typing import Annotated, Literal, NoReturn, cast, get_args

from fastapi import Depends, HTTPException, Request

logger = logging.getLogger(__name__)

ClientName = Literal["automation", "ops-app"]
CLIENTS: tuple[ClientName, ...] = get_args(ClientName)
MAX_SKEW_SECONDS = 300

# Digits only: int() alone would also take signs, spaces and underscores. Bounded in length,
# because int() refuses thousands of digits with an exception.
_SECONDS = re.compile(r"[0-9]{1,12}")


@dataclass(frozen=True)
class SignedRequest:
    client: ClientName
    # The bytes the signature was checked against: parse these and nothing else.
    body: bytes


def sign(secret: bytes, timestamp: str, body: bytes) -> str:
    mac = hmac.new(secret, f"{timestamp}.".encode() + body, hashlib.sha256)
    return f"sha256={mac.hexdigest()}"


def _refuse(reason: str) -> NoReturn:
    # One answer for every failure, so that it does not tell which check to get past next.
    logger.warning("Signed request refused: %s", reason)
    raise HTTPException(status_code=401, detail="Unauthorized")


async def verify_signature(request: Request) -> SignedRequest:
    headers = request.headers
    name = headers.get("x-fixwell-client", "")
    secrets: dict[str, bytes] = request.app.state.hmac_secrets
    secret = secrets.get(name)
    if secret is None:
        _refuse("unknown_client")
    timestamp = headers.get("x-fixwell-timestamp", "")
    if not _SECONDS.fullmatch(timestamp):
        _refuse("bad_timestamp")
    if abs(request.app.state.clock() - int(timestamp)) > MAX_SKEW_SECONDS:
        _refuse("stale_timestamp")
    # A GET is signed over nothing. Its body is not read either: unlike a POST's, its size has
    # not been checked.
    body = b"" if request.method == "GET" else await request.body()
    sent = headers.get("x-fixwell-signature", "")
    # As bytes: compare_digest raises on a str that is not ASCII.
    if not hmac.compare_digest(sign(secret, timestamp, body).encode(), sent.encode("latin-1")):
        _refuse("bad_signature")
    return SignedRequest(client=cast(ClientName, name), body=body)


Signed = Annotated[SignedRequest, Depends(verify_signature)]


def require_ops_app(signed: Signed) -> SignedRequest:
    if signed.client != "ops-app":
        raise HTTPException(status_code=403, detail="Forbidden")
    return signed


FromOpsApp = Annotated[SignedRequest, Depends(require_ops_app)]
