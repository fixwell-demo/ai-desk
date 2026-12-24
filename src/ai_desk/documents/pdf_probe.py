"""Looks into an uploaded PDF, in a process of its own: `python -I -m ai_desk.documents.pdf_probe`.

A hostile file can make a parser loop, recurse or fill the memory. Here the caller can end
all of that with a timeout, and the server's own process is never the one that suffers.
Reads the file from standard input and prints `{"pages": n}` or `{"reason": "<code>"}`.
"""

import contextlib
import json
import resource
import sys
from io import BytesIO

from pypdf import PdfReader
from pypdf.errors import DependencyError
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject

MAX_PAGES = 5
# More than a densely printed page holds. It bounds what one page can cost in tokens.
MAX_PAGE_TEXT = 6_000
MAX_OBJECTS = 100_000
MAX_MEMORY_BYTES = 768 * 1024 * 1024
MAX_CPU_SECONDS = 10

# Scripts, attached files, XFA forms and actions that run by themselves.
ACTIVE_KEYS = frozenset({"/JS", "/JavaScript", "/EmbeddedFiles", "/EF", "/AA", "/XFA"})
# What an action may do besides moving within the document or opening a link.
ACTIVE_ACTIONS = frozenset(
    {
        "/JavaScript",
        "/Launch",
        "/SubmitForm",
        "/ImportData",
        "/GoToR",
        "/GoToE",
        "/Rendition",
        "/Movie",
        "/Sound",
        "/RichMediaExecute",
    }
)
ACTIVE_SUBTYPES = frozenset({"/FileAttachment", "/RichMedia", "/Movie", "/Screen", "/Sound", "/3D"})


def _resolved(value: object) -> object:
    return value.get_object() if isinstance(value, IndirectObject) else value


def _has_active_content(trailer: DictionaryObject) -> bool:
    """Walks everything the trailer leads to: the catalog, its name trees, actions, pages."""
    seen: set[tuple[int, int]] = set()
    stack: list[object] = [trailer]
    visited = 0
    while stack:
        item = stack.pop()
        if isinstance(item, IndirectObject):
            key = (item.idnum, item.generation)
            if key in seen:
                continue
            seen.add(key)
            item = item.get_object()
        visited += 1
        if visited > MAX_OBJECTS:
            raise ValueError("too many objects")
        if isinstance(item, DictionaryObject):
            if ACTIVE_KEYS.intersection(item.keys()):
                return True
            action, subtype = _resolved(item.get("/S")), _resolved(item.get("/Subtype"))
            if isinstance(action, str) and action in ACTIVE_ACTIONS:
                return True
            if isinstance(subtype, str) and subtype in ACTIVE_SUBTYPES:
                return True
            stack.extend(item.values())
        elif isinstance(item, ArrayObject):
            stack.extend(item)
    return False


def probe(data: bytes) -> dict[str, int | str]:
    try:
        reader = PdfReader(BytesIO(data), strict=False)
    except DependencyError:
        # An AES-encrypted file: it cannot even be opened without a cryptography library.
        return {"reason": "encrypted"}
    if reader.is_encrypted:
        return {"reason": "encrypted"}
    pages = len(reader.pages)
    if pages > MAX_PAGES:
        return {"reason": "too_many_pages"}
    if pages < 1:
        return {"reason": "unreadable"}
    if _has_active_content(reader.trailer):
        return {"reason": "active_content"}
    if any(len(page.extract_text()) > MAX_PAGE_TEXT for page in reader.pages):
        return {"reason": "unreadable"}
    return {"pages": pages}


def _limit_resources() -> None:
    for limit, value in (
        (resource.RLIMIT_CPU, MAX_CPU_SECONDS),
        (resource.RLIMIT_AS, MAX_MEMORY_BYTES),
    ):
        # macOS refuses a limit on the address space; the timeout still holds there.
        with contextlib.suppress(ValueError, OSError):
            resource.setrlimit(limit, (value, value))


def main() -> None:
    _limit_resources()
    data = sys.stdin.buffer.read()
    try:
        answer = probe(data)
    except Exception:
        answer = {"reason": "unreadable"}
    print(json.dumps(answer))


if __name__ == "__main__":
    main()
