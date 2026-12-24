"""Files built from bytes, and answers for the replay transport, for the document tests."""

import json
import struct
import zlib
from io import BytesIO
from typing import Any

from claude_replay import CASSETTE_DIR
from pypdf import PdfWriter

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def png_chunk(kind: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(kind + payload)
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)


def make_png(width: int = 80, height: int = 60, *, text: bytes | None = None) -> bytes:
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    # The pixels are never decoded here, so a tiny stream stands for any size.
    chunks = [png_chunk(b"IHDR", header)]
    if text is not None:
        chunks.append(png_chunk(b"tEXt", text))
    chunks += [png_chunk(b"IDAT", zlib.compress(b"\x00" * 16)), png_chunk(b"IEND", b"")]
    return PNG_SIGNATURE + b"".join(chunks)


def _segment(marker: int, payload: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload


def make_jpeg(width: int = 80, height: int = 60, *, comment: bytes | None = None) -> bytes:
    parts = [b"\xff\xd8", _segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")]
    if comment is not None:
        parts.append(_segment(0xFE, comment))
    frame = struct.pack(">BHHB", 8, height, width, 1) + b"\x01\x11\x00"
    parts.append(_segment(0xC0, frame))
    parts.append(_segment(0xDA, b"\x01\x01\x00\x00\x3f\x00"))
    # Entropy-coded data with a stuffed byte and a restart marker, then the end of the image.
    parts.append(b"\x12\xff\x00\x34\xff\xd0\x56\xff\xd9")
    return b"".join(parts)


def page_tree_pdf(kids: list[str], count: int | None = None) -> bytes:
    """A page tree whose kids have the given `/Type` entries, such as "/Type /Page"."""
    references = " ".join(f"{3 + index} 0 R" for index in range(len(kids)))
    total = len(kids) if count is None else count
    return pdf_from_objects(
        [
            "<< /Type /Catalog /Pages 2 0 R >>",
            f"<< /Type /Pages /Kids [{references}] /Count {total} >>",
            *[f"<< {kind} /Parent 2 0 R /MediaBox [0 0 200 200] >>" for kind in kids],
        ]
    )


def updated_pdf(catalog: str) -> bytes:
    """A PDF with an incremental update section that replaces the catalog."""
    base = make_pdf()
    previous = int(base.rsplit(b"startxref\n", 1)[1].split()[0])
    body = f"1 0 obj\n<< /Type /Catalog /Pages 2 0 R {catalog} >>\nendobj\n".encode()
    table = len(base) + len(body)
    update = (
        f"xref\n1 1\n{len(base):010} 00000 n \ntrailer\n<< /Size 6 /Root 1 0 R "
        f"/Prev {previous} >>\nstartxref\n{table}\n%%EOF\n"
    )
    return base + body + update.encode()


def xref_stream_pdf(*, object_stream: bool = False) -> bytes:
    """A PDF 1.5 file: a cross-reference stream, and optionally the page in an object stream."""
    page = "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>"
    objects = {
        1: "<< /Type /Catalog /Pages 2 0 R >>",
        2: "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    }
    if object_stream:
        content = f"3 0 {page}"
        objects[4] = (
            f"<< /Type /ObjStm /N 1 /First 4 /Length {len(content)} >>\n"
            f"stream\n{content}\nendstream"
        )
    else:
        objects[3] = page
    out = bytearray(b"%PDF-1.7\n")
    entries = {0: (0, 0, 65535)}
    for number, body in objects.items():
        entries[number] = (1, len(out), 0)
        out += f"{number} 0 obj\n{body}\nendobj\n".encode()
    if object_stream:
        entries[3] = (2, 4, 0)
    table = len(out)
    number = max(entries) + 1
    entries[number] = (1, table, 0)
    rows = b"".join(
        struct.pack(">BIH", *entries.get(index, (0, 0, 0))) for index in range(number + 1)
    )
    out += (
        f"{number} 0 obj\n<< /Type /XRef /Size {number + 1} /W [1 4 2] /Root 1 0 R "
        f"/Length {len(rows)} >>\nstream\n"
    ).encode()
    out += rows + f"\nendstream\nendobj\nstartxref\n{table}\n%%EOF\n".encode()
    return bytes(out)


def rewritten_by_pypdf(data: bytes) -> bytes:
    """The same document as another program writes it."""
    out = BytesIO()
    PdfWriter(clone_from=BytesIO(data)).write(out)
    return out.getvalue()


def pdf_from_objects(objects: list[str]) -> bytes:
    """A PDF of the given objects, numbered from 1; the first one is the catalog."""
    out = bytearray(b"%PDF-1.7\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n".encode()
    out += f"startxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def make_pdf(
    pages: int = 1,
    *,
    catalog: str = "",
    page: str = "",
    text: str = "",
    extra: tuple[str, ...] = (),
) -> bytes:
    """`extra` objects get the numbers from 100 - len(extra) on: see `first_extra`."""
    first_page = 3
    kids = " ".join(f"{first_page + index} 0 R" for index in range(pages))
    font = first_page + pages
    content = font + 1
    resources = f"/Resources << /Font << /F1 {font} 0 R >> >>"
    stream = f"BT /F1 2 Tf 5 100 Td ({text}) Tj ET"
    objects = [
        f"<< /Type /Catalog /Pages 2 0 R {catalog} >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {pages} >>",
        *[
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] {resources} "
            f"/Contents {content} 0 R {page} >>"
        ]
        * pages,
        "<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        *extra,
    ]
    return pdf_from_objects(objects)


def first_extra(pages: int = 1) -> int:
    return pages + 5


def encrypted_pdf(user_password: str) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.encrypt(user_password=user_password, owner_password="owner", algorithm="RC4-128")  # noqa: S106
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


ANSWER: dict[str, Any] = {
    "document_type": "invoice",
    "vendor_name": "Kestrel Quay Plumbing",
    "document_number": "KQP-0417",
    "customer_name": "Fixwell Home Services",
    "job_reference": None,
    "issue_date": "2026-12-02",
    "due_date": "2026-12-16",
    "currency": "USD",
    "subtotal": "100.00",
    "tax": "20.00",
    "total": "120.00",
    "line_items": [
        {"description": "Labour", "quantity": "2", "unit_price": "50.00", "amount": "100.00"}
    ],
    "notes": None,
    "unreadable": [],
}


def counted(input_tokens: object) -> dict[str, Any]:
    """An answer of the token-counting endpoint."""
    body = {"input_tokens": input_tokens}
    return {"count_tokens": True, "response": {"status": 200, "body": body}}


def cassette(name: str) -> list[dict[str, Any]]:
    """An extraction cassette, or one of triage's where only the failure matters."""
    directory = CASSETTE_DIR / "documents" if name.startswith("extraction_") else CASSETTE_DIR
    interactions = json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))[
        "interactions"
    ]
    # A triage cassette stands for the paid call; extraction counts the tokens before it.
    return interactions if directory.name == "documents" else [counted(1900), *interactions]


def answering(text: str) -> list[dict[str, Any]]:
    """The interactions of `extraction_ok` with another text in place of the answer."""
    interactions = cassette("extraction_ok")
    interactions[1]["response"]["body"]["content"][-1]["text"] = text
    return interactions
