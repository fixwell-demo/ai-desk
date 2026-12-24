import stat
import time
from pathlib import Path
from uuid import UUID

import pytest
from documents_support import (
    PNG_SIGNATURE,
    encrypted_pdf,
    first_extra,
    make_jpeg,
    make_pdf,
    make_png,
    pdf_from_objects,
    png_chunk,
)

from ai_desk.documents import files
from ai_desk.documents.files import (
    MAX_FILE_BYTES,
    RejectedFile,
    inspect_file,
    read_file,
    save_file,
)


@pytest.mark.parametrize(
    ("data", "media_type", "pages", "size"),
    [
        (make_png(80, 60), "image/png", 1, (80, 60)),
        (make_png(50, 8000), "image/png", 1, (50, 8000)),
        (make_jpeg(640, 480), "image/jpeg", 1, (640, 480)),
        (make_jpeg(8000, 50, comment=b"scanned"), "image/jpeg", 1, (8000, 50)),
        (make_pdf(1), "application/pdf", 1, None),
        (make_pdf(5, text="Job sheet"), "application/pdf", 5, None),
        # A destination to open at, and a link, are not active content.
        (make_pdf(catalog="/OpenAction [3 0 R /Fit]"), "application/pdf", 1, None),
        (
            make_pdf(
                page="/Annots [<< /Subtype /Link /A << /S /URI /URI (https://example.com) >> >>]"
            ),
            "application/pdf",
            1,
            None,
        ),
    ],
    ids=["png", "png-limits", "jpeg", "jpeg-limits", "pdf", "pdf-5", "pdf-destination", "pdf-link"],
)
def test_accepted(data: bytes, media_type: str, pages: int, size: tuple[int, int] | None) -> None:
    document = inspect_file(data)

    assert (document.media_type, document.pages) == (media_type, pages)
    assert document.data == data
    assert (None if document.width is None else (document.width, document.height)) == size


def _launch_by_reference() -> bytes:
    return make_pdf(
        catalog=f"/OpenAction {first_extra()} 0 R",
        extra=("<< /S /Launch /F (calc.exe) >>",),
    )


REJECTED: dict[str, tuple[bytes, str]] = {
    "executable": (b"MZ\x90\x00" + b"\x00" * 200, "unsupported_type"),
    "svg": (b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>', "unsupported_type"),
    "gif": (b"GIF89a\x50\x00\x3c\x00\x00\x00\x00;", "unsupported_type"),
    "webp": (b"RIFF\x1a\x00\x00\x00WEBPVP8L\x00\x00\x00\x00", "unsupported_type"),
    "html": (b"<!doctype html><script>alert(1)</script>", "unsupported_type"),
    "zip": (b"PK\x03\x04" + b"\x00" * 60, "unsupported_type"),
    "text": (b"just some words", "unsupported_type"),
    "empty": (b"", "empty"),
    "one-byte-over": (make_png() + b"\x00" * (MAX_FILE_BYTES + 1 - len(make_png())), "too_large"),
    "png-49": (make_png(49, 60), "image_too_small"),
    "png-49-high": (make_png(60, 49), "image_too_small"),
    "png-8001": (make_png(8001, 60), "image_too_big"),
    "png-header-only-8001": (
        PNG_SIGNATURE + png_chunk(b"IHDR", make_png(8001, 60)[16:29]),
        "image_too_big",
    ),
    "jpeg-49": (make_jpeg(49, 60), "image_too_small"),
    "jpeg-8001": (make_jpeg(60, 8001), "image_too_big"),
    "png-truncated": (make_png()[:-20], "unreadable"),
    "png-signature-only": (PNG_SIGNATURE, "unreadable"),
    "png-bad-crc": (make_png()[:-1] + b"\x00", "unreadable"),
    "png-trailing": (make_png() + b"extra", "unreadable"),
    "png-markup": (make_png(text=b"c\x00<SCRIPT>alert(1)</script>"), "unreadable"),
    "jpeg-truncated": (make_jpeg()[:-4], "unreadable"),
    "jpeg-cut-in-header": (make_jpeg()[:12], "unreadable"),
    "jpeg-trailing": (make_jpeg() + b"PK\x03\x04", "unreadable"),
    "jpeg-pdf-comment": (make_jpeg(comment=b"%PDF-1.7"), "unreadable"),
    "pdf-zip": (make_pdf(catalog="/X (PK\x03\x04)"), "unreadable"),
    "pdf-trailing": (make_pdf() + b"<html>", "unreadable"),
    "pdf-truncated": (make_pdf()[:-30], "unreadable"),
    "pdf-garbage": (b"%PDF-1.7\nnot a document\n%%EOF", "unreadable"),
    "pdf-no-pages": (make_pdf(0), "unreadable"),
    "pdf-6-pages": (make_pdf(6), "too_many_pages"),
    "pdf-encrypted": (encrypted_pdf("secret"), "encrypted"),
    "pdf-owner-password-only": (encrypted_pdf(""), "encrypted"),
    "pdf-javascript-name-tree": (
        make_pdf(catalog="/Names << /JavaScript << /Names [(a) << /JS (x) >>] >> >>"),
        "active_content",
    ),
    "pdf-escaped-javascript": (
        make_pdf(catalog="/OpenAction << /S /J#61vaScript >>"),
        "active_content",
    ),
    "pdf-embedded-files": (
        make_pdf(catalog="/Names << /EmbeddedFiles << /Names [] >> >>"),
        "active_content",
    ),
    "pdf-launch-on-open": (
        make_pdf(catalog="/OpenAction << /S /Launch /F (calc.exe) >>"),
        "active_content",
    ),
    "pdf-launch-by-reference": (_launch_by_reference(), "active_content"),
    "pdf-catalog-aa": (make_pdf(catalog="/AA << >>"), "active_content"),
    "pdf-page-aa": (make_pdf(page="/AA << /O << /S /JavaScript /JS (x) >> >>"), "active_content"),
    "pdf-attachment-annotation": (
        make_pdf(page="/Annots [<< /Subtype /FileAttachment >>]"),
        "active_content",
    ),
    "pdf-xfa": (make_pdf(catalog="/AcroForm << /XFA [] >>"), "active_content"),
    # A page tree that contains itself.
    "pdf-recursive": (
        pdf_from_objects(
            ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [2 0 R] /Count 1 >>"]
        ),
        "unreadable",
    ),
    "pdf-too-much-text": (make_pdf(text="word " * 2000), "unreadable"),
}


@pytest.mark.parametrize(("data", "reason"), REJECTED.values(), ids=REJECTED.keys())
def test_rejected(data: bytes, reason: str) -> None:
    started = time.monotonic()

    with pytest.raises(RejectedFile) as refusal:
        inspect_file(data)

    assert refusal.value.reason == reason
    assert refusal.value.message.endswith(".")
    assert time.monotonic() - started < files.PROBE_TIMEOUT_SECONDS + 5


def test_a_parse_that_takes_too_long_is_a_rejection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files, "PROBE_TIMEOUT_SECONDS", 0.001)

    with pytest.raises(RejectedFile) as refusal:
        inspect_file(make_pdf())

    assert refusal.value.reason == "unreadable"


# Storage


def test_stored_under_a_new_name_with_no_access_for_others(tmp_path: Path) -> None:
    directory = tmp_path / "uploads"
    document = inspect_file(make_png())

    first = save_file(directory, document)
    second = save_file(directory, document)

    assert first != second
    assert sorted(path.name for path in directory.iterdir()) == sorted(
        [f"{first}.png", f"{second}.png"]
    )
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((directory / f"{first}.png").stat().st_mode) == 0o600
    assert read_file(directory, first, "image/png") == document.data


@pytest.mark.parametrize(
    ("data", "extension"), [(make_jpeg(), ".jpg"), (make_pdf(), ".pdf")], ids=["jpeg", "pdf"]
)
def test_the_extension_is_that_of_the_detected_type(
    tmp_path: Path, data: bytes, extension: str
) -> None:
    file_id = save_file(tmp_path, inspect_file(data))

    assert [path.name for path in tmp_path.iterdir()] == [f"{file_id}{extension}"]


def test_a_link_in_place_of_a_stored_file_is_not_followed(tmp_path: Path) -> None:
    secret = tmp_path / "secret"
    secret.write_bytes(b"not yours")
    file_id = UUID(int=1)
    (tmp_path / f"{file_id}.png").symlink_to(secret)

    assert read_file(tmp_path, file_id, "image/png") is None


def test_nothing_is_left_behind_when_writing_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(files.os, "replace", fail)

    with pytest.raises(OSError):
        save_file(tmp_path, inspect_file(make_png()))

    assert list(tmp_path.iterdir()) == []
