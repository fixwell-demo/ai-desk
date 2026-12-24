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
    page_tree_pdf,
    pdf_from_objects,
    png_chunk,
    rewritten_by_pypdf,
    updated_pdf,
    xref_stream_pdf,
)

from ai_desk.documents import files
from ai_desk.documents.files import (
    MAX_FILE_BYTES,
    RejectedFile,
    inspect_file,
    read_file,
    save_file,
)
from ai_desk.documents.samples import load_document_samples

SAMPLES = load_document_samples()


PAGE = "/Type /Page"
JS = "<< /S /JavaScript /JS (app.alert) >>"


def _shadow_object() -> bytes:
    """An object defined a second time, which the table does not point at."""
    shadow = f"1 0 obj\n<< /Type /Catalog /Pages 2 0 R /OpenAction {JS} >>\nendobj\n"
    return make_pdf().replace(b"xref\n0", shadow.encode() + b"xref\n0", 1)


def _unlisted_object() -> bytes:
    hidden = b"99 0 obj\n<< /Type /Page >>\nendobj\n"
    return make_pdf().replace(b"xref\n0", hidden + b"xref\n0", 1)


def _table_from_one() -> bytes:
    """Parses, but only after a warning: the table does not start at object 0."""
    return make_pdf().replace(b"xref\n0 6\n0000000000 65535 f \n", b"xref\n1 5\n")


def _stamp_with_text() -> bytes:
    stream = "BT /F1 2 Tf 5 100 Td (words) Tj ET"
    form = f"<< /Type /XObject /Subtype /Form /BBox [0 0 9 9] /Length {len(stream)} >>"
    number = first_extra()
    return make_pdf(
        page=f"/Annots [<< /Subtype /Stamp /Rect [0 0 9 9] /AP << /N {number} 0 R >> >>]",
        extra=(f"{form}\nstream\n{stream}\nendstream",),
    )


PAGE_OBJECT = "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 9 9] >>"


def _second_tree(pages: int) -> bytes:
    """A second `/Pages` hidden behind a name with a NUL, which other parsers end at it."""
    kids = " ".join(f"{5 + index} 0 R" for index in range(pages))
    return pdf_from_objects(
        [
            "<< /Type /Catalog /Pages 2 0 R /Pages\0 4 0 R >>",
            "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            PAGE_OBJECT,
            f"<< /Type /Pages /Kids [{kids}] /Count {pages} >>",
            *[PAGE_OBJECT.replace("2 0 R", "4 0 R")] * pages,
        ]
    )


def _redefined(prefix: str = "x", header: str = "1 0 obj", *, listed: bool = False) -> bytes:
    """A second catalog before the table; `listed` adds a second subsection that names it."""
    base = make_pdf()
    table = base.index(b"xref\n0")
    catalog = f"<< /Type /Catalog /Pages 2 0 R /OpenAction {JS} >>"
    hidden = f"{prefix}{header}\n{catalog}\nendobj\n".encode()
    out = base[:table] + hidden + base[table:]
    out = out.replace(b"startxref\n%d" % table, b"startxref\n%d" % (table + len(hidden)))
    if listed:
        row = f"1 1\n{table + len(prefix):010} 00000 n \n".encode()
        out = out.replace(b"trailer", row + b"trailer")
    return out


def _number_twice_in_the_table() -> bytes:
    """Nothing hidden in the body: the table alone names object 1 a second time."""
    base = make_pdf()
    offset = base.index(b"1 0 obj")
    return base.replace(b"trailer", f"1 1\n{offset:010} 00000 n \ntrailer".encode())


def _link(uri: str) -> bytes:
    return make_pdf(page=f"/Annots [<< /Subtype /Link /A << /S /URI /URI ({uri}) >> >>]")


def _launch_by_reference() -> bytes:
    return make_pdf(
        catalog=f"/OpenAction {first_extra()} 0 R",
        extra=("<< /S /Launch /F (calc.exe) >>",),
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
        (
            make_pdf(catalog="/OpenAction << /S /GoTo /D [3 0 R /Fit] >>"),
            "application/pdf",
            1,
            None,
        ),
        (
            make_pdf(page="/Annots [<< /Subtype /Link /Dest [3 0 R /Fit] >>]"),
            "application/pdf",
            1,
            None,
        ),
        (SAMPLES["job-sheet"].path.read_bytes(), "application/pdf", 2, None),
        (rewritten_by_pypdf(SAMPLES["job-sheet"].path.read_bytes()), "application/pdf", 2, None),
        (rewritten_by_pypdf(make_pdf(5, text="Parts")), "application/pdf", 5, None),
        (make_pdf(catalog="/AcroForm << /Fields [] >>"), "application/pdf", 1, None),
        (_link("http://example.com/a"), "application/pdf", 1, None),
        (_link("  HTTPS://example.com/a  "), "application/pdf", 1, None),
        (_link("MailTo:office@example.com"), "application/pdf", 1, None),
    ],
    ids=[
        "png",
        "png-limits",
        "jpeg",
        "jpeg-limits",
        "pdf",
        "pdf-5",
        "pdf-destination",
        "pdf-link",
        "pdf-goto",
        "pdf-link-dest",
        "pdf-sample",
        "pdf-other-producer",
        "pdf-other-producer-5",
        "pdf-empty-form",
        "pdf-http-link",
        "pdf-https-link-padded",
        "pdf-mailto-link",
    ],
)
def test_accepted(data: bytes, media_type: str, pages: int, size: tuple[int, int] | None) -> None:
    document = inspect_file(data)

    assert (document.media_type, document.pages) == (media_type, pages)
    assert document.data == data
    assert (None if document.width is None else (document.width, document.height)) == size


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
    # A page tree that other parsers would count differently.
    "tree-kid-foo": (page_tree_pdf([PAGE] + ["/Type /Foo"] * 599), "unreadable"),
    "tree-kid-string": (page_tree_pdf([PAGE] + ["/Type (Page)"] * 99), "unreadable"),
    "tree-kid-string-name": (page_tree_pdf([PAGE, "/Type (/Page)"]), "unreadable"),
    "tree-kid-template": (page_tree_pdf([PAGE] + ["/Type /Template"] * 99), "unreadable"),
    "tree-kid-untyped": (page_tree_pdf([PAGE, ""]), "unreadable"),
    "tree-kid-page-with-kids": (page_tree_pdf([PAGE + " /Kids [3 0 R]"]), "unreadable"),
    "tree-count-larger": (page_tree_pdf([PAGE] * 2, count=4), "unreadable"),
    "tree-count-smaller": (page_tree_pdf([PAGE] * 3, count=1), "unreadable"),
    "tree-same-page-twice": (
        pdf_from_objects(
            [
                "<< /Type /Catalog /Pages 2 0 R >>",
                "<< /Type /Pages /Kids [3 0 R 3 0 R] /Count 2 >>",
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 9 9] >>",
            ]
        ),
        "unreadable",
    ),
    "tree-600-pages": (page_tree_pdf([PAGE] * 600), "too_many_pages"),
    # What one parser reads and another may not.
    "incremental-update": (updated_pdf(f"/OpenAction {JS}"), "unreadable"),
    "harmless-incremental-update": (updated_pdf(""), "unreadable"),
    "two-eof-markers": (make_pdf(catalog="/X (%%EOF)"), "unreadable"),
    "xref-stream": (xref_stream_pdf(), "unreadable"),
    "object-stream": (xref_stream_pdf(object_stream=True), "unreadable"),
    "shadow-object": (_shadow_object(), "unreadable"),
    "unlisted-object": (_unlisted_object(), "unreadable"),
    "parser-warning": (_table_from_one(), "unreadable"),
    "duplicate-open-action": (
        make_pdf(catalog=f"/OpenAction [3 0 R /Fit] /OpenAction {JS}"),
        "unreadable",
    ),
    "duplicate-names": (
        make_pdf(catalog=f"/Names << >> /Names << /JavaScript << /Names [(a) {JS}] >> >>"),
        "unreadable",
    ),
    "junk-before-a-key": (make_pdf(catalog=f"/X @@ /OpenAction {JS}"), "unreadable"),
    "duplicate-action-type": (
        make_pdf(catalog="/OpenAction << /S /GoTo /D [3 0 R /Fit] /S /Launch /F (calc.exe) >>"),
        "unreadable",
    ),
    "uri-open-action": (
        make_pdf(catalog="/OpenAction << /S /URI /URI (https://example.com) >>"),
        "active_content",
    ),
    "goto-then-uri": (
        make_pdf(
            catalog="/OpenAction << /S /GoTo /D [3 0 R /Fit] "
            "/Next << /S /URI /URI (https://example.com) >> >>"
        ),
        "active_content",
    ),
    "goto-then-script": (
        make_pdf(catalog=f"/OpenAction << /S /GoTo /D [3 0 R /Fit] /Next [{JS}] >>"),
        "active_content",
    ),
    "link-then-script": (
        make_pdf(
            page="/Annots [<< /Subtype /Link /A << /S /URI /URI (https://example.com) "
            f"/Next {JS} >> >>]"
        ),
        "active_content",
    ),
    "open-action-not-a-page": (make_pdf(catalog="/OpenAction [2 0 R /Fit]"), "active_content"),
    "goto-by-name": (make_pdf(catalog="/OpenAction << /S /GoTo /D (top) >>"), "active_content"),
    # Names another parser ends earlier than this one does.
    "nul-after-open-action": (
        make_pdf(catalog=f"/OpenAction\0{JS}"),
        "unreadable",
    ),
    "nul-after-kids-and-count": (
        pdf_from_objects(
            [
                "<< /Type /Catalog /Pages 2 0 R >>",
                "<< /Type /Pages /Kids [3 0 R] /Count 1 /Kids\0[3 0 R 4 0 R] /Count\0 2 >>",
                PAGE_OBJECT,
                PAGE_OBJECT,
            ]
        ),
        "unreadable",
    ),
    "nul-after-second-pages": (_second_tree(600), "unreadable"),
    "nul-in-a-name-value": (
        make_pdf(catalog="/OpenAction << /S /JavaScript\0/JS\0(x) >>"),
        "unreadable",
    ),
    "nul-in-the-trailer": (
        make_pdf().replace(b"/Root 1 0 R", b"/Root 1 0 R /Root\0 1 0 R"),
        "unreadable",
    ),
    "escaped-nul-in-a-name": (make_pdf(catalog="/X /Y#00"), "unreadable"),
    "no-break-space-in-a-name": (make_pdf(catalog=f"/OpenAction\xa0{JS}"), "unreadable"),
    "space-in-a-name": (make_pdf(catalog="/X /Two#20Words"), "unreadable"),
    # A second definition that a scan of the file would find.
    "redefined-after-a-letter": (_redefined(), "unreadable"),
    "redefined-after-a-comment-sign": (_redefined("%."), "unreadable"),
    "redefined-with-a-comment-inside": (_redefined("", "1 0 %\nobj"), "unreadable"),
    "redefined-in-a-second-subsection": (_redefined(listed=True), "unreadable"),
    "number-twice-in-the-table": (_number_twice_in_the_table(), "unreadable"),
    # Where a link may lead.
    "link-javascript": (_link("javascript:alert"), "active_content"),
    "link-file": (_link("file:///etc/passwd"), "active_content"),
    "link-data": (_link("data:text/html,x"), "active_content"),
    "link-without-scheme": (_link("example.com/x"), "active_content"),
    "link-then-javascript": (
        make_pdf(
            page="/Annots [<< /Subtype /Link /A << /S /URI /URI (https://example.com) "
            "/Next << /S /URI /URI (javascript:alert) >> >> >>]"
        ),
        "active_content",
    ),
    "outline-javascript-link": (
        make_pdf(
            catalog="/Outlines << /First << /Title (x) "
            "/A << /S /URI /URI (javascript:alert) >> >> >>"
        ),
        "active_content",
    ),
    # Text that the page cap would not see.
    "annotation-free-text": (
        make_pdf(page="/Annots [<< /Subtype /FreeText /Contents (" + "word " * 50000 + ") >>]"),
        "unreadable",
    ),
    "annotation-stamp": (_stamp_with_text(), "unreadable"),
    "link-with-appearance": (
        make_pdf(page="/Annots [<< /Subtype /Link /Dest [3 0 R /Fit] /AP << >> >>]"),
        "unreadable",
    ),
    "link-without-target": (make_pdf(page="/Annots [<< /Subtype /Link >>]"), "unreadable"),
    "form-fields": (
        make_pdf(catalog="/AcroForm << /Fields [<< /FT /Tx /V (words) >>] >>"),
        "unreadable",
    ),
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


PHOTO = "Try a photo or screenshot of the page instead."


def test_a_probe_that_cannot_be_started_is_a_rejection(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise BlockingIOError(35, "Resource temporarily unavailable")

    monkeypatch.setattr(files.subprocess, "run", fail)

    with pytest.raises(RejectedFile) as refusal:
        inspect_file(make_pdf())

    assert refusal.value.reason == "unreadable"
    assert "BlockingIOError" in caplog.text
    assert "temporarily" not in caplog.text


@pytest.mark.parametrize(
    "name", ["pdf-garbage", "pdf-truncated", "pdf-zip", "object-stream", "annotation-stamp"]
)
def test_an_unreadable_pdf_suggests_a_picture(name: str) -> None:
    with pytest.raises(RejectedFile) as refusal:
        inspect_file(REJECTED[name][0])

    assert refusal.value.message.endswith(PHOTO)


@pytest.mark.parametrize("name", ["png-truncated", "jpeg-trailing", "pdf-encrypted"])
def test_other_rejections_do_not_suggest_it(name: str) -> None:
    with pytest.raises(RejectedFile) as refusal:
        inspect_file(REJECTED[name][0])

    assert PHOTO not in refusal.value.message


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
