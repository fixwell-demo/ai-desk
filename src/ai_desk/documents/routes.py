"""The extraction endpoints. Rate limit, origin and body size are checked before, in security."""

import asyncio
import logging
from collections.abc import AsyncGenerator
from typing import cast
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import Headers, UploadFile
from starlette.formparsers import MultiPartParser

from ai_desk.documents.files import RejectedFile, read_file
from ai_desk.documents.samples import DocumentSample
from ai_desk.documents.service import Extractor, ExtractResponse, stored_media_type
from ai_desk.security import MAX_BODY_BYTES, MAX_UPLOAD_BODY_BYTES, client_key, is_multipart
from ai_desk.triage.service import hash_ip

logger = logging.getLogger(__name__)

router = APIRouter()

BAD_SHAPE = "Send one file part named file, or JSON with a sample_id."


class SampleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sample_id: str = Field(max_length=60)


class _InMemoryParser(MultiPartParser):
    # Beyond this size a part would go to a temporary file; no accepted body is larger.
    spool_max_size = MAX_UPLOAD_BODY_BYTES


async def _read_body(request: Request, limit: int) -> bytes:
    """Counts what really arrives, whatever Content-Length said."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise HTTPException(status_code=413, detail="Request body too large")
    return bytes(body)


async def _single_file(headers: Headers, body: bytes) -> bytes:
    async def stream() -> AsyncGenerator[bytes]:
        yield body
        yield b""

    try:
        form = await _InMemoryParser(headers, stream(), max_files=1, max_fields=0).parse()
        items = form.multi_items()
    except Exception:  # whatever the parser makes of a hostile body
        raise HTTPException(status_code=422, detail=BAD_SHAPE) from None
    if len(items) != 1 or items[0][0] != "file" or not isinstance(items[0][1], UploadFile):
        raise HTTPException(status_code=422, detail=BAD_SHAPE)
    return await items[0][1].read()


def _extractor(request: Request) -> Extractor:
    state = request.app.state
    return Extractor(
        ip_hash=hash_ip(
            state.ip_hash_secret, client_key(request.scope, state.settings.client_ip_header)
        ),
        settings=state.settings,
        client=state.claude_client,
        sessionmaker=state.sessionmaker,
        slots=state.live_slots,
    )


@router.post("/api/extract", response_model=ExtractResponse)
async def create_extraction(request: Request) -> ExtractResponse | JSONResponse:
    content_type = request.headers.get("content-type", "")
    if is_multipart(content_type):
        extractor = _extractor(request)
        # Decided before the upload is read: when nothing can run, nothing is taken in.
        reason = await extractor.refusal()
        if reason:
            return ExtractResponse(mode="unavailable", reason=reason)
        body = await _read_body(request, MAX_UPLOAD_BODY_BYTES)
        data = await _single_file(request.headers, body)
        try:
            return await extractor.upload(data)
        except RejectedFile as rejected:
            # The reason and the size only: never the name the client gave the file.
            logger.info("Upload rejected: %s, %d bytes", rejected.reason, len(data))
            return JSONResponse(
                {"detail": "rejected", "reason": rejected.reason, "message": rejected.message}, 422
            )
    if content_type.partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(status_code=422, detail=BAD_SHAPE)
    body = await _read_body(request, MAX_BODY_BYTES)
    try:
        payload = SampleRequest.model_validate_json(body)
    except ValidationError:
        raise HTTPException(status_code=422, detail=BAD_SHAPE) from None
    sample: DocumentSample | None = request.app.state.document_samples.get(payload.sample_id)
    if sample is None:
        raise HTTPException(status_code=404, detail="Unknown sample")
    return await _extractor(request).sample(sample)


@router.get("/documents/{file_id}")
async def uploaded_document(file_id: str, request: Request) -> Response:
    try:
        wanted = UUID(file_id)
    except ValueError:
        raise HTTPException(404) from None
    if str(wanted) != file_id:
        raise HTTPException(404)
    try:
        media_type = await stored_media_type(request.app.state.sessionmaker, wanted)
    except SQLAlchemyError as error:
        logger.error("Extraction database failed: %s", type(error).__name__)
        raise HTTPException(503) from None
    if media_type is None:
        raise HTTPException(404)
    directory = request.app.state.settings.upload_dir
    data = await asyncio.to_thread(read_file, directory, wanted, media_type)
    if data is None:
        raise HTTPException(404)
    # The security headers add nosniff and a sandboxing policy for this path.
    disposition = (
        'attachment; filename="document.pdf"' if media_type == "application/pdf" else "inline"
    )
    return Response(
        data,
        media_type=media_type,
        headers={"Content-Disposition": disposition, "Cache-Control": "private, no-store"},
    )


@router.get("/sample-documents/{sample_id}")
async def sample_document(sample_id: str, request: Request) -> Response:
    # Only a name in the list: the path is never built from the request.
    samples = cast(dict[str, DocumentSample], request.app.state.document_samples)
    sample = samples.get(sample_id)
    if sample is None:
        raise HTTPException(404)
    data = await asyncio.to_thread(sample.path.read_bytes)
    return Response(data, media_type=sample.media_type, headers={"Content-Disposition": "inline"})
