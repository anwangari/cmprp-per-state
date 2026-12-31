"""A PDF inside a ZIP: `https://...zip#part-of-its-name` (#49)."""

import json
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from conftest import FixtureServer, Route

from cmprp import fetch as fetch_mod
from cmprp.fetch import FetchError, PageResult, fetch_page

HANDBOOK, OTHER = "Handbook of the test program.", "Another test document."


def make_pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /Contents 4 0 R /Resources 6 0 R >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        "<< /Font << /F1 5 0 R >> >>",
    ]
    out, offsets = "%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n"
    table = "".join(f"{offset:010} 00000 n \n" for offset in offsets)
    size = len(objects) + 1
    return (
        f"{out}xref\n0 {size}\n0000000000 65535 f \n{table}"
        f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{len(out)}\n%%EOF\n"
    ).encode()


def make_zip(*files: tuple[str, bytes], method: int = zipfile.ZIP_DEFLATED) -> bytes:
    out = BytesIO()
    with zipfile.ZipFile(out, "w", method) as archive:
        for name, data in files:
            archive.writestr(name, data)
    return out.getvalue()


BOOK = ("CMP Handbook_June 2026.pdf", make_pdf(HANDBOOK))
FORM = ("Application form.pdf", make_pdf(OTHER))


@pytest.fixture
def snap(tmp_path: Path) -> Path:
    return tmp_path / "snaps"


def get(
    server: FixtureServer,
    body: bytes,
    snap: Path,
    part: str = "#handbook",
    content_type: str = "application/zip",
) -> PageResult:
    server.routes["/a.zip"] = Route(body, headers={"Content-Type": content_type})
    return fetch_page(server.url("/a.zip") + part, snapshot_dir=snap, backoff=(0, 0))


def kind(server: FixtureServer, body: bytes, snap: Path, part: str = "#handbook"):
    with pytest.raises(FetchError) as info:
        get(server, body, snap, part)
    assert info.value.url == server.url("/a.zip") + part
    assert info.value.kind in fetch_mod.errors.KINDS
    assert not snap.exists()
    assert server.hits["/a.zip"] == 1  # the same file would fail again
    return info.value.kind


def test_reads_the_named_pdf(server, snap):
    result = get(server, make_zip(FORM, BOOK), snap)
    assert (result.text, result.method) == (HANDBOOK, "pdf")
    assert result.content_type == "application/pdf"
    assert result.url == server.url("/a.zip#handbook")


def test_snapshot_keeps_the_pdf_and_no_name_from_the_zip(server, snap, tmp_path):
    result = get(server, make_zip(("../../handbook.pdf", BOOK[1])), snap)
    files = {path.name for path in tmp_path.rglob("*") if path.is_file()}
    assert files == {"page.pdf", "text.txt", "meta.json"}
    assert (result.snapshot_path / "page.pdf").read_bytes() == BOOK[1]
    meta = json.loads((result.snapshot_path / "meta.json").read_text())
    assert meta["method"] == "pdf"


@pytest.mark.parametrize("content_type", ["text/html", "application/pdf", ""])
def test_zip_is_known_by_its_first_bytes(server, snap, content_type):
    assert get(server, make_zip(BOOK), snap, content_type=content_type).text == HANDBOOK


@pytest.mark.parametrize("part", ["#HANDBOOK", "#handbook_june%202026"])
def test_match_ignores_case_and_url_encoding(server, snap, part):
    assert get(server, make_zip(FORM, BOOK), snap, part).text == HANDBOOK


def test_only_pdf_file_names_count(server, snap):
    files = [
        ("handbook.docx", b"x"),
        ("handbook/form.pdf", FORM[1]),
        ("handbook/", b""),
    ]
    assert get(server, make_zip(*files, BOOK), snap).text == HANDBOOK
    server.hits.clear()
    assert kind(server, make_zip(*files), snap / "2") == "zip"


@pytest.mark.parametrize("part", ["", "#", "#%20", "#budget"])
def test_no_name_or_no_match(server, snap, part):
    assert kind(server, make_zip(BOOK), snap, part) == "zip"


def test_more_than_one_match(server, snap):
    assert kind(server, make_zip(BOOK, ("old handbook.PDF", FORM[1])), snap) == "zip"


def test_empty_zip(server, snap):
    assert kind(server, make_zip(), snap) == "zip"


def test_cut_off_zip(server, snap):
    assert kind(server, make_zip(BOOK)[:-30], snap) == "zip"


def test_damaged_content(server, snap):
    body = make_zip(BOOK, method=zipfile.ZIP_STORED)
    assert kind(server, body.replace(b"Handbook of", b"Handbook if"), snap) == "zip"


def test_encrypted_file(server, snap):
    body = bytearray(make_zip(BOOK))
    body[6] |= 1  # the flag in the file's own header, then in the directory
    body[body.index(b"PK\x01\x02") + 8] |= 1
    assert kind(server, bytes(body), snap) == "zip"


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_compression_that_cannot_be_limited(server, snap, method):
    assert kind(server, make_zip(BOOK, method=method), snap) == "zip"


def test_broken_pdf_in_the_zip(server, snap):
    assert kind(server, make_zip(("handbook.pdf", b"%PDF-1.4 x")), snap) == "pdf_parse"


def test_zip_over_the_limit(server, snap, monkeypatch):
    body = make_zip(BOOK)
    monkeypatch.setattr(fetch_mod.http, "MAX_ZIP_BYTES", len(body))
    assert get(server, body, snap).text == HANDBOOK
    server.hits.clear()
    monkeypatch.setattr(fetch_mod.http, "MAX_ZIP_BYTES", len(body) - 1)
    assert kind(server, body, snap / "2") == "too_large"


def test_pdf_over_the_limit(server, snap, monkeypatch):
    monkeypatch.setattr(fetch_mod.http, "MAX_PDF_BYTES", len(BOOK[1]))
    assert get(server, make_zip(BOOK), snap).text == HANDBOOK
    server.hits.clear()
    monkeypatch.setattr(fetch_mod.http, "MAX_PDF_BYTES", len(BOOK[1]) - 1)
    assert kind(server, make_zip(BOOK), snap / "2") == "too_large"


def test_huge_pdf_stops_early(server, snap, monkeypatch):
    unpacked: list[int] = []
    read = zipfile.ZipExtFile.read

    def counted(self, n=-1):
        data = read(self, n)
        unpacked.append(len(data))
        return data

    monkeypatch.setattr(zipfile.ZipExtFile, "read", counted)
    monkeypatch.setattr(fetch_mod.http, "MAX_PDF_BYTES", 100_000)
    body = make_zip(("handbook.pdf", b"%PDF" + b"0" * 20_000_000))
    assert len(body) < 100_000
    assert kind(server, body, snap) == "too_large"
    assert sum(unpacked) < 200_000


def test_page_and_pdf_addresses_with_a_part_are_unchanged(server, snap):
    server.file("/basic", "basic.html", "text/html; charset=utf-8")
    server.file("/sample.pdf", "sample.pdf", "application/pdf")
    for path in ("/basic", "/sample.pdf"):
        plain, part = (
            fetch_page(server.url(path) + end, snapshot_dir=snap)
            for end in ("", "#cmp-reinvestment-program")
        )
        assert (part.text, part.method) == (plain.text, plain.method)
        assert part.content_type == plain.content_type
