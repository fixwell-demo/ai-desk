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


def cassette(name: str) -> list[dict[str, Any]]:
    """An extraction cassette, or one of triage's where only the failure matters."""
    directory = CASSETTE_DIR / "documents" if name.startswith("extraction_") else CASSETTE_DIR
    data = json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))
    return data["interactions"]


def answering(text: str) -> list[dict[str, Any]]:
    """The interactions of `extraction_ok` with another text in place of the answer."""
    interactions = cassette("extraction_ok")
    interactions[0]["response"]["body"]["content"][-1]["text"] = text
    return interactions
