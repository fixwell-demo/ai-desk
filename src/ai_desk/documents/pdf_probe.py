"""Looks into an uploaded PDF, in a process of its own: `python -I -m ai_desk.documents.pdf_probe`.

A hostile file can make a parser loop, recurse or fill the memory. Here the caller can end
all of that with a timeout, and the server's own process is never the one that suffers.
Reads the file from standard input and prints `{"pages": n}` or `{"reason": "<code>"}`.

Other programs, the API among them, parse the file their own way. So nothing is forgiven
here: whatever another parser might read differently is refused.
"""

import contextlib
import json
import logging
import re
import resource
import sys
import warnings
from io import BytesIO

from pypdf import PdfReader
from pypdf.errors import DependencyError
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NumberObject,
)

MAX_PAGES = 5
# More than a densely printed page holds. An early refusal only: what bounds the cost is the
# API's own token count, taken before anything is paid for.
MAX_PAGE_TEXT = 6_000
MAX_TREE_NODES = 1_000
MAX_TREE_DEPTH = 16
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

# "12 0 obj", as a parser scanning the whole file would find it.
_SPACE = rb"[\x00\t\n\x0c\r ]+"
_OBJECT_HEADER = re.compile(
    rb"(?<![0-9A-Za-z.])([0-9]{1,10})" + _SPACE + rb"([0-9]{1,5})" + _SPACE + rb"obj(?![A-Za-z])"
)
_STARTXREF = re.compile(rb"startxref" + _SPACE + rb"([0-9]{1,10})")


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


def _value(node: DictionaryObject, key: str) -> object:
    return _resolved(node.raw_get(key)) if key in node else None


def _objects_accounted_for(data: bytes, reader: PdfReader) -> bool:
    """One revision, one classic cross-reference table, and every object in the file listed."""
    if data.count(b"%%EOF") != 1 or data.count(b"startxref") != 1:
        return False
    if reader.xref_objStm or "/Prev" in reader.trailer or "/XRefStm" in reader.trailer:
        return False
    start = _STARTXREF.search(data)
    if start is None or not data.startswith(b"xref", int(start[1])):
        return False
    seen: set[int] = set()
    for header in _OBJECT_HEADER.finditer(data):
        number, generation = int(header[1]), int(header[2])
        # A second definition, or one the table does not point at, is what a parser that
        # scans the file would read and this one would not.
        if number in seen or reader.xref.get(generation, {}).get(number) != header.start():
            return False
        seen.add(number)
    return True


def _page_tree(root: DictionaryObject) -> list[IndirectObject]:
    """The pages, walked here: every node has to be exactly what it says."""
    pages: list[IndirectObject] = []
    seen: set[tuple[int, int]] = set()

    def walk(reference: object, depth: int) -> int:
        if not isinstance(reference, IndirectObject) or depth > MAX_TREE_DEPTH:
            raise ValueError("not a page tree")
        key = (reference.idnum, reference.generation)
        if key in seen or len(seen) >= MAX_TREE_NODES:
            raise ValueError("a node twice, or too many")
        seen.add(key)
        node = reference.get_object()
        if not isinstance(node, DictionaryObject):
            raise ValueError("a node that is not a dictionary")
        kind = _value(node, "/Type")
        if not isinstance(kind, NameObject):
            raise ValueError("a node without a type")
        if kind == "/Page" and "/Kids" not in node:
            pages.append(reference)
            return 1
        kids = _value(node, "/Kids")
        if kind != "/Pages" or not isinstance(kids, ArrayObject):
            raise ValueError("neither a page nor a list of pages")
        leaves = sum(walk(kid, depth + 1) for kid in kids)
        count = _value(node, "/Count")
        if not isinstance(count, NumberObject) or count != leaves:
            raise ValueError("a count that is not the number of pages")
        return leaves

    walk(root.raw_get("/Pages"), 0)
    return pages


def _is_page_destination(destination: object, pages: set[tuple[int, int]]) -> bool:
    if not isinstance(destination, ArrayObject) or not destination:
        return False
    page = destination[0]
    return isinstance(page, IndirectObject) and (page.idnum, page.generation) in pages


def _opens_only_a_page(root: DictionaryObject, pages: set[tuple[int, int]]) -> bool:
    """What happens on opening: nothing, or a move to a page of this document."""
    opening = _value(root, "/OpenAction")
    if opening is None:
        return True
    if isinstance(opening, ArrayObject):
        return _is_page_destination(opening, pages)
    actions: list[object] = [opening]
    seen: set[int] = set()
    while actions:
        action = _resolved(actions.pop())
        if not isinstance(action, DictionaryObject) or id(action) in seen:
            return False
        seen.add(id(action))
        if _value(action, "/S") != "/GoTo":
            return False
        if not _is_page_destination(_value(action, "/D"), pages):
            return False
        following = _value(action, "/Next")
        if isinstance(following, ArrayObject):
            actions.extend(following)
        elif following is not None:
            actions.append(following)
    return True


def _is_plain_link(annotation: object) -> bool:
    link = _resolved(annotation)
    if not isinstance(link, DictionaryObject) or _value(link, "/Subtype") != "/Link":
        return False
    if "/AP" in link:
        return False
    if "/A" not in link:
        return "/Dest" in link
    action = _value(link, "/A")
    return isinstance(action, DictionaryObject) and _value(action, "/S") == "/URI"


def _holds_more_than_pages(root: DictionaryObject, pages: list[IndirectObject]) -> bool:
    """Notes, stamps and form fields carry text that extracting a page's text misses."""
    form = _value(root, "/AcroForm")
    if isinstance(form, DictionaryObject) and _value(form, "/Fields") not in (None, []):
        return True
    for reference in pages:
        page = reference.get_object()
        assert isinstance(page, DictionaryObject)  # noqa: S101 - the tree walk says so
        annotations = _value(page, "/Annots")
        if annotations is None:
            continue
        if not isinstance(annotations, ArrayObject):
            return True
        if not all(_is_plain_link(item) for item in annotations):
            return True
    return False


def _inspect(data: bytes) -> dict[str, int | str]:
    try:
        # Strict: duplicate keys, junk and a broken table are errors, not guesses.
        reader = PdfReader(BytesIO(data), strict=True)
    except DependencyError:
        # An AES-encrypted file: it cannot even be opened without a cryptography library.
        return {"reason": "encrypted"}
    if reader.is_encrypted:
        return {"reason": "encrypted"}
    if not _objects_accounted_for(data, reader):
        return {"reason": "unreadable"}
    root = _resolved(reader.trailer.raw_get("/Root"))
    if not isinstance(root, DictionaryObject) or _value(root, "/Type") != "/Catalog":
        return {"reason": "unreadable"}
    pages = _page_tree(root)
    if len(pages) > MAX_PAGES:
        return {"reason": "too_many_pages"}
    if not pages:
        return {"reason": "unreadable"}
    numbers = {(page.idnum, page.generation) for page in pages}
    if _has_active_content(reader.trailer) or not _opens_only_a_page(root, numbers):
        return {"reason": "active_content"}
    if _holds_more_than_pages(root, pages) or len(reader.pages) != len(pages):
        return {"reason": "unreadable"}
    if any(len(page.extract_text()) > MAX_PAGE_TEXT for page in reader.pages):
        return {"reason": "unreadable"}
    return {"pages": len(pages)}


class _Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.count = 0

    def emit(self, record: logging.LogRecord) -> None:
        self.count += 1


def probe(data: bytes) -> dict[str, int | str]:
    """`_inspect`, where anything the parser remarks on makes the file unreadable."""
    records = _Records()
    parser_log = logging.getLogger("pypdf")
    parser_log.addHandler(records)
    parser_log.setLevel(logging.DEBUG)
    parser_log.propagate = False
    with warnings.catch_warnings(record=True) as warned:
        warnings.simplefilter("always")
        answer = _inspect(data)
    if "pages" in answer and (records.count or warned):
        return {"reason": "unreadable"}
    return answer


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
