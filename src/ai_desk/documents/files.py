"""What an uploaded file really is, and where it is kept.

Everything is decided from the file's own bytes: its name and the content type the client
claimed are never looked at. Images are not decoded; only their structure is walked.
"""

import json
import logging
import os
import re
import struct
import subprocess
import sys
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, get_args
from uuid import UUID, uuid4

from ai_desk.documents.pdf_probe import MAX_PAGES

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 5 * 1024 * 1024
MIN_SIDE = 50
MAX_SIDE = 8000
PROBE_TIMEOUT_SECONDS = 10.0

MediaType = Literal["image/png", "image/jpeg", "application/pdf"]
EXTENSIONS: dict[MediaType, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "application/pdf": ".pdf",
}
RejectReason = Literal[
    "unsupported_type",
    "too_large",
    "empty",
    "image_too_small",
    "image_too_big",
    "too_many_pages",
    "encrypted",
    "unreadable",
    "active_content",
]
MESSAGES: dict[RejectReason, str] = {
    "unsupported_type": "Only PNG, JPEG and PDF files can be read.",
    "too_large": "The file is larger than 5 MB.",
    "empty": "The file is empty.",
    "image_too_small": f"The image is smaller than {MIN_SIDE} pixels on one side.",
    "image_too_big": f"The image is larger than {MAX_SIDE} pixels on one side.",
    "too_many_pages": f"The PDF has more than {MAX_PAGES} pages.",
    "encrypted": "The PDF is encrypted or password protected.",
    "unreadable": (
        "The file could not be read: it is damaged or unusual in its structure, holds notes "
        "or form fields beside its pages, or has more text than this demo reads."
    ),
    "active_content": "The PDF holds scripts, attached files or actions, which are not accepted.",
}

_PNG = b"\x89PNG\r\n\x1a\n"
_JPEG = b"\xff\xd8\xff"
_PDF = b"%PDF-"
# Signatures of other formats that must not appear near the start of an accepted file.
_FOREIGN = (
    b"%pdf-",
    b"pk\x03\x04",
    _PNG.lower(),
    b"gif87a",
    b"gif89a",
    b"<html",
    b"<!doctype html",
    b"<script",
    b"<svg",
    b"\x7felf",
    b"rar!\x1a\x07",
)
# Start-of-frame markers; the others in this range define tables.
_JPEG_FRAMES = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
# Within a scan, FF is followed by 00 (a data byte) or a restart marker; anything else ends it.
_JPEG_AFTER_SCAN = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]")


# The check of a PDF refuses many ordinary ones: say what works instead.
PICTURE_INSTEAD = "Try a photo or screenshot of the page instead."


class RejectedFile(Exception):
    def __init__(self, reason: RejectReason, *, pdf: bool = False) -> None:
        super().__init__(reason)
        self.reason: RejectReason = reason
        self.message = MESSAGES[reason]
        if pdf and reason == "unreadable":
            self.message = f"{self.message} {PICTURE_INSTEAD}"


@dataclass(frozen=True)
class Document:
    data: bytes = field(repr=False)
    media_type: MediaType
    pages: int
    # Of an image; a PDF has none.
    width: int | None = None
    height: int | None = None


def _check_sides(width: int, height: int) -> None:
    if min(width, height) < MIN_SIDE:
        raise RejectedFile("image_too_small")
    if max(width, height) > MAX_SIDE:
        raise RejectedFile("image_too_big")


def _png(data: bytes) -> Document:
    position = len(_PNG)
    size: tuple[int, int] | None = None
    has_pixels = False
    while position + 12 <= len(data):
        length, kind = struct.unpack_from(">I4s", data, position)
        end = position + 12 + length
        if end > len(data) or zlib.crc32(data[position + 4 : end - 4]) != int.from_bytes(
            data[end - 4 : end]
        ):
            break
        if size is None:
            if kind != b"IHDR" or length != 13:
                break
            size = struct.unpack_from(">II", data, position + 8)
            _check_sides(*size)
        elif kind == b"IHDR":
            break
        elif kind == b"IDAT":
            has_pixels = True
        elif kind == b"IEND":
            # Nothing may follow the end of the image.
            if length or end != len(data) or not has_pixels:
                break
            return Document(data, "image/png", 1, *size)
        position = end
    raise RejectedFile("unreadable")


def _jpeg(data: bytes) -> Document:
    position = 2
    size: tuple[int, int] | None = None
    has_scan = False
    while position + 1 < len(data) and data[position] == 0xFF:
        while position + 1 < len(data) and data[position] == 0xFF:
            position += 1
        marker = data[position]
        position += 1
        if marker == 0xD9:
            # Nothing may follow the end of the image.
            if size is None or not has_scan or position != len(data):
                break
            return Document(data, "image/jpeg", 1, *size)
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if marker in (0x00, 0xD8) or position + 2 > len(data):
            break
        length = int.from_bytes(data[position : position + 2])
        if length < 2 or position + length > len(data):
            break
        if marker in _JPEG_FRAMES:
            if size is not None or length < 7:
                break
            height, width = struct.unpack_from(">HH", data, position + 3)
            size = (width, height)
            _check_sides(width, height)
        position += length
        if marker == 0xDA:
            has_scan = True
            following = _JPEG_AFTER_SCAN.search(data, position)
            if following is None:
                break
            position = following.start()
    raise RejectedFile("unreadable")


def _pdf(data: bytes) -> Document:
    if not data.rstrip(b"\x00\t\n\r ").endswith(b"%%EOF"):
        raise RejectedFile("unreadable")
    try:
        # Isolated, with an empty environment: the child needs no key and no database URL.
        finished = subprocess.run(  # noqa: S603 - a fixed command; the file goes to stdin
            [sys.executable, "-I", "-m", "ai_desk.documents.pdf_probe"],
            input=data,
            capture_output=True,
            timeout=PROBE_TIMEOUT_SECONDS,
            env={},
            check=True,
        )
        answer = json.loads(finished.stdout)
    except OSError as error:
        # No process to look with: nothing is accepted unseen.
        logger.error("PDF probe could not be started: %s", type(error).__name__)
        raise RejectedFile("unreadable") from None
    except (subprocess.SubprocessError, ValueError):
        raise RejectedFile("unreadable") from None
    if "pages" in answer:
        return Document(data, "application/pdf", int(answer["pages"]))
    reason = answer.get("reason")
    raise RejectedFile(reason if reason in get_args(RejectReason) else "unreadable")


def inspect_file(data: bytes) -> Document:
    """The document the bytes are, or `RejectedFile`. Blocks while a PDF is parsed."""
    if not data:
        raise RejectedFile("empty")
    if len(data) > MAX_FILE_BYTES:
        raise RejectedFile("too_large")
    for signature, read in ((_PNG, _png), (_JPEG, _jpeg), (_PDF, _pdf)):
        if data.startswith(signature):
            try:
                head = data[1:1024].lower()
                if any(foreign in head for foreign in _FOREIGN):
                    raise RejectedFile("unreadable")
                return read(data)
            except RejectedFile as rejected:
                raise RejectedFile(rejected.reason, pdf=signature == _PDF) from None
    raise RejectedFile("unsupported_type")


def file_path(upload_dir: Path, file_id: UUID, media_type: MediaType) -> Path:
    return upload_dir / f"{file_id}{EXTENSIONS[media_type]}"


def save_file(upload_dir: Path, document: Document) -> UUID:
    """Stores the file under a new name. Raises `OSError`, leaving nothing behind."""
    if not upload_dir.is_dir():
        upload_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        upload_dir.chmod(0o700)  # the umask may have narrowed the mode given to mkdir
    file_id = uuid4()
    temporary = upload_dir / f".{file_id}.tmp"
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(descriptor, 0o600)
            stream.write(document.data)
        # Under its real name only once it is complete.
        os.replace(temporary, file_path(upload_dir, file_id, document.media_type))
    finally:
        temporary.unlink(missing_ok=True)
    return file_id


def read_file(upload_dir: Path, file_id: UUID, media_type: MediaType) -> bytes | None:
    try:
        descriptor = os.open(
            file_path(upload_dir, file_id, media_type), os.O_RDONLY | os.O_NOFOLLOW
        )
    except OSError:
        return None
    with os.fdopen(descriptor, "rb") as stream:
        return stream.read()
