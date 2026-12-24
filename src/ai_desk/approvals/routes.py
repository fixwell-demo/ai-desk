"""The signed endpoints. Rate limit, origin and body size are checked before them, in security."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from ai_desk.approvals import service
from ai_desk.approvals.cursor import MAX_CURSOR_LENGTH, decode_cursor, encode_cursor
from ai_desk.approvals.schemas import Decision, InquiryCreated, Item, ItemPage, ItemStatus
from ai_desk.signing import FromOpsApp, Signed, require_ops_app
from ai_desk.triage.service import hash_ip, log_database_error

router = APIRouter(prefix="/api/v1")

RETRY_AFTER_SECONDS = 60


def _parse[M: BaseModel](model: type[M], body: bytes) -> M:
    try:
        return model.model_validate_json(body)
    except ValidationError as error:
        # Where and what kind only: messages and unknown field names can repeat the input.
        detail: list[dict[str, Any]] = [
            {
                "type": item["type"],
                "loc": item["loc"][:-1] if item["type"] == "extra_forbidden" else item["loc"],
            }
            for item in error.errors()
        ]
        raise HTTPException(status_code=422, detail=detail) from None


def _json(model: BaseModel, status_code: int = 200) -> JSONResponse:
    return JSONResponse(model.model_dump(mode="json"), status_code=status_code)


@asynccontextmanager
async def _queue() -> AsyncGenerator[None]:
    try:
        yield
    except SQLAlchemyError as error:
        log_database_error(error)
        raise HTTPException(status_code=503, detail="store_unavailable") from None


@router.post("/triage", status_code=201, response_model=None)
async def submit_inquiry(signed: Signed, request: Request) -> JSONResponse:
    event = _parse(InquiryCreated, signed.body)
    state = request.app.state
    try:
        created, response = await service.intake(
            event,
            source=signed.client,
            ip_hash=hash_ip(state.ip_hash_secret, signed.client),
            settings=state.settings,
            client=state.claude_client,
            sessionmaker=state.sessionmaker,
            directory=state.directory,
            slots=state.live_slots,
        )
    except service.LiveUnavailable as unavailable:
        return JSONResponse(
            {"detail": "live_unavailable", "reason": unavailable.reason},
            status_code=503,
            headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
        )
    except service.TriageFailed as failed:
        return JSONResponse(
            {"detail": "triage_failed", "error_code": failed.error_code}, status_code=502
        )
    return _json(response, 201 if created else 200)


@router.get("/approvals", dependencies=[Depends(require_ops_app)])
async def list_approvals(
    request: Request,
    status: ItemStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[str | None, Query(max_length=MAX_CURSOR_LENGTH)] = None,
) -> ItemPage:
    after = None
    if cursor is not None:
        try:
            after = decode_cursor(cursor)
        except ValueError:
            detail = [{"type": "cursor_invalid", "loc": ["query", "cursor"]}]
            raise HTTPException(status_code=422, detail=detail) from None
    async with _queue():
        # One more than asked for, to know whether there is a next page.
        rows = await service.list_items(
            request.app.state.sessionmaker, status=status, after=after, limit=limit + 1
        )
    items = [Item.of(row) for row in rows[:limit]]
    next_cursor = None
    if len(rows) > limit:
        next_cursor = encode_cursor(items[-1].created_at, items[-1].id)
    return ItemPage(items=items, next_cursor=next_cursor)


@router.get("/approvals/{item_id}", dependencies=[Depends(require_ops_app)])
async def get_approval(item_id: UUID, request: Request) -> Item:
    async with _queue():
        row = await service.get_item(request.app.state.sessionmaker, item_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Not Found")
    return Item.of(row)


# The item is named in the body, never in the URL: the signature does not cover the path.
@router.post("/approvals/decisions", response_model=None)
async def decide_approval(signed: FromOpsApp, request: Request) -> JSONResponse:
    decision = _parse(Decision, signed.body)
    async with _queue():
        decided, row = await service.decide(request.app.state.sessionmaker, decision)
    if row is None:
        raise HTTPException(status_code=404, detail="Not Found")
    if decided:
        return _json(Item.of(row))
    return JSONResponse(
        {"detail": "already_decided", "item": Item.of(row).model_dump(mode="json")},
        status_code=409,
    )
