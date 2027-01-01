import json
import re
import time
from io import BytesIO
from pathlib import Path

import pytest
from conftest import FIXTURES, FixtureServer, Route
from pypdf import PdfWriter

from cmprp import fetch as fetch_mod
from cmprp.fetch import FetchError, PageResult, copy_snapshot_to_fixture, fetch_page

HTML = "text/html; charset=utf-8"
FAST = {"backoff": (0, 0)}


def fake_renderer(html: str, calls: list[str] | None = None):
    def render(url: str) -> str:
        if calls is not None:
            calls.append(url)
        return html

    return render


@pytest.fixture
def snap(tmp_path: Path) -> Path:
    return tmp_path / "snaps"


@pytest.fixture
def srv(server: FixtureServer) -> FixtureServer:
    server.file("/basic", "basic.html", HTML)
    server.file("/moved", "moved.html", HTML)
    server.file("/sample.pdf", "sample.pdf", "application/pdf")
    return server


def get(srv: FixtureServer, path: str, snap: Path, **kw) -> PageResult:
    kw.setdefault("backoff", (0, 0))
    return fetch_page(srv.url(path), snapshot_dir=snap, **kw)


def err(srv: FixtureServer, path: str, snap: Path, **kw) -> FetchError:
    with pytest.raises(FetchError) as info:
        get(srv, path, snap, **kw)
    return info.value


# --- API ---------------------------------------------------------------------


def test_result_fields(srv, snap):
    r = get(srv, "/basic", snap)
    assert r.url == srv.url("/basic") == r.final_url
    assert r.content_type == "text/html"
    assert r.method == "http"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z", r.fetched_at)
    assert len(r.sha256) == 64
    assert isinstance(r.snapshot_path, Path)


def test_same_bytes_same_text_and_hash(srv, snap):
    a, b = get(srv, "/basic", snap), get(srv, "/basic", snap)
    assert a.text == b.text and a.sha256 == b.sha256


def test_sha256_is_of_utf8_text(srv, snap):
    import hashlib

    r = get(srv, "/basic", snap)
    assert r.sha256 == hashlib.sha256(r.text.encode("utf-8")).hexdigest()


def test_fetch_error_has_kind_and_url(srv, snap):
    e = err(srv, "/missing", snap)
    assert (e.kind, e.url) == ("http_404", srv.url("/missing"))


# --- HTML to text ------------------------------------------------------------


def test_html_text_rules(srv, snap):
    t = get(srv, "/basic", snap).text
    for gone in ("script text", "color: red", "noscript text", "template text"):
        assert gone not in t
    assert "Menu item" in t and "Footer text example.org" in t
    assert "Second paragraph with odd spacing." in t
    assert "  " not in t and "\t" not in t
    blocks = t.split("\n\n")
    assert blocks[0] == "Basic Page" or "Basic Page" in blocks[:2]
    assert all(b and "\n" not in b for b in blocks)


def test_windows_1252_declared_in_header(srv, snap):
    srv.file("/cp", "cp1252.html", "text/html; charset=windows-1252")
    assert "It’s a grant — really." in get(srv, "/cp", snap, renderer=None).text


def test_meta_charset_used_without_header(srv, snap):
    srv.file("/meta", "meta_charset.html", "text/html")
    assert "It’s a grant — really." in get(srv, "/meta", snap).text


def test_no_charset_falls_back_to_utf8_with_replacement(srv, snap):
    body = ("<html><body><p>" + "caf\xe9 ok. " * 30 + "</p></body></html>").encode(
        "latin-1"
    )
    srv.routes["/bad"] = Route(body, headers={"Content-Type": "text/html"})
    assert "\ufffd" in get(srv, "/bad", snap).text


# --- JS-rendered pages -------------------------------------------------------


def test_thin_html_is_rescued_by_renderer(srv, snap):
    srv.file("/thin", "thin.html", HTML)
    calls: list[str] = []
    rendered = (FIXTURES / "shell_rendered.html").read_text()
    r = get(srv, "/thin", snap, renderer=fake_renderer(rendered, calls))
    assert r.method == "browser" and calls == [srv.url("/thin")]
    assert "Rendered Page" in r.text and len(r.text) >= 200


def test_js_shell_rendered_with_fake_renderer(srv, snap):
    srv.file("/shell", "shell.html", HTML)
    rendered = (FIXTURES / "shell_rendered.html").read_text()
    r = get(srv, "/shell", snap, renderer=fake_renderer(rendered))
    assert r.method == "browser" and "Rendered Page" in r.text


def test_renderer_not_called_for_long_pages(srv, snap):
    calls: list[str] = []
    r = get(srv, "/basic", snap, renderer=fake_renderer("<p>x</p>", calls))
    assert r.method == "http" and calls == []


def test_always_render_uses_the_browser_for_a_long_page(srv, snap):
    rendered = (FIXTURES / "shell_rendered.html").read_text()
    r = get(srv, "/basic", snap, always_render=True, renderer=fake_renderer(rendered))
    assert r.method == "browser"
    assert "Rendered Page" in r.text and "Basic Page" not in r.text


def test_always_render_never_falls_back_to_the_plain_page(srv, snap):
    def boom(url: str) -> str:
        raise RuntimeError("no browser")

    for renderer in (boom, fake_renderer("<p>Short</p>"), None):
        e = err(srv, "/basic", snap, always_render=True, renderer=renderer)
        assert e.kind == "empty"


def test_always_render_reads_a_pdf_as_usual(srv, snap):
    assert get(srv, "/sample.pdf", snap, always_render=True).method == "pdf"


def test_still_thin_after_render_is_empty(srv, snap):
    srv.file("/thin", "thin.html", HTML)
    e = err(srv, "/thin", snap, renderer=fake_renderer("<p>Still short</p>"))
    assert e.kind == "empty"


def test_renderer_failure_leaves_thin_page_empty(srv, snap):
    srv.file("/thin", "thin.html", HTML)

    def boom(url: str) -> str:
        raise RuntimeError("no browser")

    assert err(srv, "/thin", snap, renderer=boom).kind == "empty"


@pytest.mark.browser
def test_real_browser_renders_js_shell(srv, snap):
    pytest.importorskip("playwright")
    from cmprp.fetch import render_with_browser

    try:
        render_with_browser("about:blank")
    except Exception as exc:
        if "Executable doesn't exist" in str(exc):
            pytest.skip("chromium not installed")
        raise
    srv.file("/js", "js_shell.html", HTML)
    r = get(srv, "/js", snap)
    assert r.method == "browser" and r.final_url == srv.url("/js")
    assert "Applications open each spring" in r.text
    raw = (r.snapshot_path / "page.html").read_bytes()
    assert raw == (FIXTURES / "js_shell.html").read_bytes()
    assert (
        b"Applications open each spring"
        in (r.snapshot_path / "rendered.html").read_bytes()
    )


# --- PDFs --------------------------------------------------------------------


def test_pdf_parsed(srv, snap):
    r = get(srv, "/sample.pdf", snap)
    assert r.method == "pdf" and r.content_type == "application/pdf"
    assert "Applications are due June 1." in r.text
    assert r.linked_pdfs == []
    assert (r.snapshot_path / "page.pdf").exists()


def test_pdf_with_wrong_content_type(srv, snap):
    srv.file("/wrong", "sample.pdf", "text/html")
    r = get(srv, "/wrong", snap)
    assert r.method == "pdf" and "Applications are due" in r.text


def test_linked_pdf_fetched_via_linked_pdfs(srv, snap):
    srv.file("/linking", "linking.html", HTML)
    srv.file("/docs/sample.pdf", "sample.pdf", "application/pdf")
    page = get(srv, "/linking", snap)
    assert page.linked_pdfs == [srv.url("/docs/sample.pdf")]
    pdf = fetch_page(page.linked_pdfs[0], snapshot_dir=snap, backoff=(0, 0))
    assert pdf.method == "pdf" and "Example State grant" in pdf.text


def test_linked_pdfs_absolute_deduped_in_order(srv, snap):
    srv.file("/with_links", "basic.html", HTML)
    r = get(srv, "/with_links", snap)
    assert r.linked_pdfs == [srv.url("/docs/a.pdf"), "https://example.org/b.PDF"]


def test_image_only_pdf_is_empty(srv, snap):
    srv.file("/img.pdf", "image_only.pdf", "application/pdf")
    assert err(srv, "/img.pdf", snap).kind == "empty"


def test_broken_pdf_is_pdf_parse(srv, snap):
    srv.routes["/bad.pdf"] = Route(
        b"%PDF-1.4\ngarbage", headers={"Content-Type": "application/pdf"}
    )
    assert err(srv, "/bad.pdf", snap).kind == "pdf_parse"


@pytest.mark.parametrize("algorithm", ["AES-128", "AES-256"])
def test_aes_encrypted_pdf_without_password_parses(srv, snap, algorithm):
    writer = PdfWriter(clone_from=FIXTURES / "sample.pdf")
    writer.encrypt(user_password="", owner_password="owner", algorithm=algorithm)
    body = BytesIO()
    writer.write(body)
    srv.routes["/aes.pdf"] = Route(
        body.getvalue(), headers={"Content-Type": "application/pdf"}
    )
    assert "Applications are due June 1." in get(srv, "/aes.pdf", snap).text


def test_oversize_pdf_too_large(srv, snap, monkeypatch):
    monkeypatch.setattr(fetch_mod.http, "MAX_PDF_BYTES", 1000)
    pdf = (FIXTURES / "sample.pdf").read_bytes()
    srv.routes["/big.pdf"] = Route(
        pdf + b"0" * 5000, headers={"Content-Type": "application/pdf"}
    )
    assert err(srv, "/big.pdf", snap).kind == "too_large"


def test_pdf_exactly_at_limit_is_accepted(srv, snap, monkeypatch):
    pdf = (FIXTURES / "sample.pdf").read_bytes()
    monkeypatch.setattr(fetch_mod.http, "MAX_PDF_BYTES", len(pdf))
    srv.routes["/ok.pdf"] = Route(pdf, headers={"Content-Type": "application/pdf"})
    assert get(srv, "/ok.pdf", snap).method == "pdf"


def test_oversize_html_too_large(srv, snap, monkeypatch):
    monkeypatch.setattr(fetch_mod.http, "MAX_HTML_BYTES", 1000)
    srv.routes["/big"] = Route(b"<p>" + b"a " * 3000, headers={"Content-Type": HTML})
    assert err(srv, "/big", snap).kind == "too_large"


def test_body_read_stops_at_limit_plus_one():
    seen: list[int] = []

    def chunks():
        for _ in range(100):
            seen.append(1)
            yield b"x" * 100

    with pytest.raises(FetchError) as info:
        fetch_mod.http.read_limited(chunks(), 250, "u", deadline=None)
    assert info.value.kind == "too_large"
    assert len(seen) == 3  # stops on the chunk that passes 250 bytes


def test_cap_boundary_exact():
    read = fetch_mod.http.read_limited
    assert read([b"x" * 250], 250, "u", None) == b"x" * 250
    assert read([b"x" * 100, b"x" * 150], 250, "u", None) == b"x" * 250
    with pytest.raises(FetchError) as info:
        read([b"x" * 251], 250, "u", None)
    assert info.value.kind == "too_large"
    with pytest.raises(FetchError):
        read([b"x" * 200, b"x" * 51], 250, "u", None)


def test_http_body_exactly_at_cap_ok_and_one_over_fails(srv, snap, monkeypatch):
    html = b"<p>" + b"word " * 100 + b"</p>"
    monkeypatch.setattr(fetch_mod.http, "MAX_HTML_BYTES", len(html))
    srv.routes["/at"] = Route(html, headers={"Content-Type": HTML})
    srv.routes["/over"] = Route(html + b" ", headers={"Content-Type": HTML})
    assert get(srv, "/at", snap).method == "http"
    assert err(srv, "/over", snap).kind == "too_large"


# --- Redirects and status ----------------------------------------------------


def test_redirect_followed(srv, snap):
    srv.routes["/old"] = Route(status=301, headers={"Location": "/moved"})
    r = get(srv, "/old", snap)
    assert r.url == srv.url("/old") and r.final_url == srv.url("/moved")
    assert "Moved Page" in r.text


def test_ten_redirects_ok_eleven_loop(srv, snap):
    for i in range(12):
        srv.routes[f"/h{i}"] = Route(status=302, headers={"Location": f"/h{i + 1}"})
    srv.file("/h12", "basic.html", HTML)
    assert err(srv, "/h0", snap).kind == "redirect_loop"
    assert get(srv, "/h2", snap).final_url == srv.url("/h12")  # exactly 10 hops


def test_redirect_loop(srv, snap):
    srv.routes["/loop"] = Route(status=302, headers={"Location": "/loop"})
    assert err(srv, "/loop", snap).kind == "redirect_loop"


@pytest.mark.parametrize(
    "location",
    [
        "https://[broken",
        "https://xn--abc.test",
        "https://a.test:port/",
        "http://127.0.0.1:99999/",
        "https://a..test/",
        f"https://{'a' * 64}.test/",
        "https:///x",
        "mailto:a",
    ],
)
def test_malformed_redirect_one_request(srv, snap, location):
    srv.routes["/old"] = Route(status=302, headers={"Location": location})
    e = err(srv, "/old", snap)
    assert (e.kind, e.url) == ("bad_redirect", srv.url("/old"))
    assert srv.hits["/old"] == 1


def test_404_one_request(srv, snap):
    assert err(srv, "/nope", snap).kind == "http_404"
    assert srv.hits["/nope"] == 1


@pytest.mark.parametrize("status", [400, 403, 410, 429])
def test_other_4xx_one_request(srv, snap, status):
    srv.routes["/x"] = Route(status=status)
    assert err(srv, "/x", snap).kind == "http_4xx"
    assert srv.hits["/x"] == 1


# --- Politeness --------------------------------------------------------------


def test_user_agent(srv, snap):
    get(srv, "/basic", snap)
    ua = srv.user_agents[0]
    assert re.fullmatch(
        r"cmprp-fetcher/\S+ \(\+https://github\.com/anwangari/cmprp-per-state\)", ua
    )
    assert "Mozilla" not in ua


def test_default_timeouts_and_backoff():
    assert (fetch_mod.http.CONNECT_TIMEOUT, fetch_mod.http.READ_TIMEOUT) == (10, 30)
    assert fetch_mod.http.TOTAL_TIMEOUT == 60
    assert fetch_mod.http.BACKOFF == (1, 2) and fetch_mod.http.ATTEMPTS == 3


def test_503_twice_then_200(srv, snap):
    srv.routes["/flaky"] = Route(
        (FIXTURES / "basic.html").read_bytes(),
        headers={"Content-Type": HTML},
        statuses=[503, 503, 200],
    )
    r = get(srv, "/flaky", snap)
    assert "Basic Page" in r.text and srv.hits["/flaky"] == 3


def test_503_forever_raises_http_5xx_after_three(srv, snap):
    srv.routes["/down"] = Route(status=503)
    assert err(srv, "/down", snap).kind == "http_5xx"
    assert srv.hits["/down"] == 3


def test_backoff_sleeps_1_then_2(srv, snap, monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(fetch_mod.http.time, "sleep", sleeps.append)
    srv.routes["/down"] = Route(status=500)
    err(srv, "/down", snap, backoff=(1, 2))
    assert sleeps == [1, 2]


def test_timeout_hit_three_times(srv, snap):
    srv.routes["/slow"] = Route(b"x", delay=0.6)
    e = err(srv, "/slow", snap, read_timeout=0.2)
    assert e.kind == "timeout" and srv.hits["/slow"] == 3


def test_total_timeout_per_attempt(srv, snap):
    srv.routes["/slow"] = Route(b"x", delay=0.6)
    start = time.monotonic()
    e = err(srv, "/slow", snap, total_timeout=0.2, read_timeout=5)
    assert e.kind == "timeout"
    assert time.monotonic() - start < 1.0  # 3 attempts x 0.2 s, not 3 x 0.6 s


def test_fragmented_headers_hit_deadline(srv, snap, monkeypatch):
    monkeypatch.setattr(fetch_mod.http, "ATTEMPTS", 1)
    srv.file("/headers", "basic.html", HTML, header_drip=0.1)
    start = time.monotonic()
    e = err(srv, "/headers", snap, total_timeout=0.3, read_timeout=5)
    assert e.kind == "timeout"
    assert time.monotonic() - start < 0.6
    assert srv.hits["/headers"] == 1
    assert srv.routes["/headers"].disconnected.wait(0.5)


def test_fragmented_headers_within_deadline(srv, snap):
    srv.file("/headers", "basic.html", HTML, header_drip=0.01)
    assert "Basic Page" in get(srv, "/headers", snap, total_timeout=0.5).text


def test_redirect_headers_and_body_share_deadline(srv, snap, monkeypatch):
    monkeypatch.setattr(fetch_mod.http, "ATTEMPTS", 1)
    srv.routes["/start"] = Route(status=302, headers={"Location": "/end"}, delay=0.15)
    srv.routes["/end"] = Route(b"abcd", header_drip=0.015, drip=0.06)
    e = err(srv, "/start", snap, total_timeout=0.4, read_timeout=5)
    assert e.kind == "timeout" and e.url == srv.url("/start")
    assert srv.hits["/end"] == 1


def test_retry_after_fragmented_headers_gets_fresh_deadline(srv, snap):
    srv.routes["/retry"] = Route(
        (FIXTURES / "basic.html").read_bytes(),
        headers={"Content-Type": HTML, "Location": "/slow"},
        statuses=[302, 200],
        header_drip=0.01,
    )
    srv.routes["/slow"] = Route(header_drip=0.1)
    result = get(srv, "/retry", snap, total_timeout=0.3, read_timeout=5)
    assert "Basic Page" in result.text
    assert srv.hits == {"/retry": 2, "/slow": 1}


def test_connect_error_retried_then_raised(snap, monkeypatch):
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    calls: list[int] = []
    real = fetch_mod.http._attempt

    def counting(*a, **kw):
        calls.append(1)
        return real(*a, **kw)

    monkeypatch.setattr(fetch_mod.http, "_attempt", counting)
    with pytest.raises(FetchError) as info:
        fetch_page(f"http://127.0.0.1:{port}/", snapshot_dir=snap, backoff=(0, 0))
    assert info.value.kind == "connect" and len(calls) == 3


# --- Snapshots ---------------------------------------------------------------


def test_snapshot_written(srv, snap):
    import hashlib

    r = get(srv, "/basic", snap)
    key = hashlib.sha256(srv.url("/basic").encode()).hexdigest()
    assert r.snapshot_path.parent == snap / key
    assert r.snapshot_path.name.startswith(r.fetched_at + "-")
    assert (r.snapshot_path / "page.html").read_bytes() == (
        FIXTURES / "basic.html"
    ).read_bytes()
    assert (r.snapshot_path / "text.txt").read_text(encoding="utf-8") == r.text
    meta = json.loads((r.snapshot_path / "meta.json").read_text())
    assert "text" not in meta
    assert meta["sha256"] == r.sha256 and meta["method"] == "http"
    assert meta["linked_pdfs"] == r.linked_pdfs


def test_pdf_snapshot_names(srv, snap):
    r = get(srv, "/sample.pdf", snap)
    assert sorted(p.name for p in r.snapshot_path.iterdir()) == [
        "meta.json",
        "page.pdf",
        "text.txt",
    ]


def test_default_snapshot_dir_is_cache(srv, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    r = fetch_page(srv.url("/basic"))
    assert r.snapshot_path.is_relative_to(Path(".cache/cmprp/snapshots"))


def test_gitignore_covers_cache():
    root = Path(__file__).parent.parent
    assert ".cache/" in (root / ".gitignore").read_text().split()
    assert ".cache" not in str(root / "data" / "latest")


def test_copy_snapshot_to_fixture(srv, snap, tmp_path):
    r = get(srv, "/basic", snap)
    dest = copy_snapshot_to_fixture(
        r.snapshot_path, "case1", fixtures_dir=tmp_path / "fx"
    )
    assert dest == tmp_path / "fx" / "case1"
    assert sorted(p.name for p in dest.iterdir()) == [
        "meta.json",
        "page.html",
        "text.txt",
    ]
    with pytest.raises(FileExistsError):
        copy_snapshot_to_fixture(r.snapshot_path, "case1", fixtures_dir=tmp_path / "fx")


def test_copy_snapshot_rejects_path_names(srv, snap, tmp_path):
    r = get(srv, "/basic", snap)
    with pytest.raises(ValueError):
        copy_snapshot_to_fixture(r.snapshot_path, "../x", fixtures_dir=tmp_path)


# --- Review round 1 ----------------------------------------------------------


def test_sniff_buffers_four_bytes_across_chunks():
    head, rest = fetch_mod.http.split_head(iter([b"%P", b"D", b"F-1.4", b"tail"]), 4)
    assert head == b"%PDF-1.4" and list(rest) == [b"tail"]


def test_sniff_short_body_returns_what_exists():
    head, rest = fetch_mod.http.split_head(iter([b"%P"]), 4)
    assert head == b"%P" and list(rest) == []


def test_pdf_signature_split_across_writes(srv, snap):
    pdf = (FIXTURES / "sample.pdf").read_bytes()
    srv.routes["/split"] = Route(pdf, headers={"Content-Type": "text/html"}, split_at=2)
    r = get(srv, "/split", snap)
    assert r.method == "pdf" and "Applications are due" in r.text


def test_valid_charset_kept_when_one_byte_undecodable(srv, snap):
    body = (
        b"<html><body><p>"
        + "It’s a grant — really. ".encode("cp1252") * 20
        + b"bad\x81byte</p>"
    )
    srv.routes["/mixed"] = Route(
        body, headers={"Content-Type": "text/html; charset=windows-1252"}
    )
    t = get(srv, "/mixed", snap).text
    assert "It’s a grant — really." in t and "\ufffd" in t


def test_hidden_attribute_text_does_not_count(srv, snap):
    page = (
        "<html><body><p>Short.</p><div hidden>"
        + "secret hidden words. " * 30
        + "</div></body></html>"
    )
    srv.routes["/hid"] = Route(page.encode(), headers={"Content-Type": HTML})
    calls: list[str] = []
    rendered = (FIXTURES / "shell_rendered.html").read_text()
    r = get(srv, "/hid", snap, renderer=fake_renderer(rendered, calls))
    assert calls and r.method == "browser" and "secret hidden" not in r.text
    assert "secret hidden" not in html_text("<p>x</p><div hidden>secret hidden</div>")


def html_text(html: str) -> str:
    from cmprp.fetch.text import html_to_text

    return html_to_text(html)


def test_base_href_used_for_pdf_links_and_bad_href_skipped():
    from cmprp.fetch.text import linked_pdfs

    html = '<base href="https://example.org/docs/"><a href="a.pdf">a</a><a href="http://[bad.pdf">b</a>'
    assert linked_pdfs(html, "https://example.org/page") == [
        "https://example.org/docs/a.pdf"
    ]


def test_render_404_is_rejected(srv, snap):
    from cmprp.fetch.render import Rendered

    srv.file("/thin", "thin.html", HTML)
    html = (FIXTURES / "shell_rendered.html").read_text()
    e = err(srv, "/thin", snap, renderer=lambda u: Rendered(html, u, 404))
    assert e.kind == "empty"


def test_render_final_url_used_for_result_and_links(srv, snap):
    from cmprp.fetch.render import Rendered

    srv.file("/thin", "thin.html", HTML)
    html = (FIXTURES / "shell_rendered.html").read_text() + '<a href="x.pdf">x</a>'
    r = get(
        srv,
        "/thin",
        snap,
        renderer=lambda u: Rendered(html, "https://example.org/a/b", 200),
    )
    assert r.method == "browser" and r.final_url == "https://example.org/a/b"
    assert r.linked_pdfs == ["https://example.org/a/x.pdf"]


def test_browser_snapshot_keeps_raw_and_rendered(srv, snap, tmp_path):
    from cmprp.fetch.snapshot import fixture_html

    srv.file("/shell", "shell.html", HTML)
    rendered = (FIXTURES / "shell_rendered.html").read_text()
    r = get(srv, "/shell", snap, renderer=fake_renderer(rendered))
    assert (r.snapshot_path / "page.html").read_bytes() == (
        FIXTURES / "shell.html"
    ).read_bytes()
    assert (r.snapshot_path / "rendered.html").read_bytes() == rendered.encode("utf-8")
    dest = copy_snapshot_to_fixture(r.snapshot_path, "b", fixtures_dir=tmp_path)
    assert sorted(p.name for p in dest.iterdir()) == [
        "meta.json",
        "page.html",
        "rendered.html",
        "text.txt",
    ]
    assert fixture_html(dest) == rendered.encode("utf-8")


def test_http_snapshot_has_no_rendered_file(srv, snap):
    assert not (get(srv, "/basic", snap).snapshot_path / "rendered.html").exists()


def test_snapshots_never_overwrite(srv, snap, monkeypatch):
    monkeypatch.setattr(fetch_mod, "_now", lambda: "2026-01-01T00:00:00.000000Z")
    srv.routes["/v"] = Route(
        lambda n: b"<p>" + (b"version %d words. " % n) * 40 + b"</p>",
        headers={"Content-Type": HTML},
    )
    a, b = get(srv, "/v", snap), get(srv, "/v", snap)
    assert a.snapshot_path != b.snapshot_path
    assert "version 1" in (a.snapshot_path / "text.txt").read_text()
    assert "version 2" in (b.snapshot_path / "text.txt").read_text()


def test_identical_content_same_instant_still_distinct(srv, snap, monkeypatch):
    monkeypatch.setattr(fetch_mod, "_now", lambda: "2026-01-01T00:00:00.000000Z")
    a, b = get(srv, "/basic", snap), get(srv, "/basic", snap)
    assert a.snapshot_path != b.snapshot_path and b.snapshot_path.exists()


def test_snapshot_write_failure_is_fetch_error(srv, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    e = err(srv, "/basic", blocker)
    assert e.kind == "snapshot_write" and e.url == srv.url("/basic")


def test_render_failure_log_has_no_url(srv, snap, caplog):
    srv.file("/thin", "thin.html", HTML)

    def boom(url: str) -> str:
        raise RuntimeError(f"failed {url}")

    with caplog.at_level("DEBUG", logger="cmprp"):
        err(srv, "/thin", snap, renderer=boom)
    records = [r for r in caplog.records if r.name.startswith("cmprp")]
    assert records and all("127.0.0.1" not in r.getMessage() for r in records)


# --- Review round 2 ----------------------------------------------------------


def test_slow_drip_body_hits_deadline(srv, snap, monkeypatch):
    monkeypatch.setattr(fetch_mod.http, "ATTEMPTS", 1)
    srv.routes["/drip"] = Route(b"x" * 100, headers={"Content-Type": HTML}, drip=0.1)
    start = time.monotonic()
    e = err(srv, "/drip", snap, total_timeout=0.3, read_timeout=5)
    assert e.kind == "timeout"
    assert time.monotonic() - start < 0.6


@pytest.mark.parametrize("charset", ["base64", "no-such-charset", "rot13"])
def test_bad_declared_charset_falls_through(srv, snap, charset):
    body = (
        "<html><body><p>" + "Plain words here. " * 30 + "</p></body></html>"
    ).encode()
    srv.routes["/cs"] = Route(
        body, headers={"Content-Type": f"text/html; charset={charset}"}
    )
    assert "Plain words here." in get(srv, "/cs", snap).text


def test_bad_header_charset_falls_to_meta(srv, snap):
    body = (
        '<html><head><meta charset="windows-1252"></head><body><p>'
        + "It’s fine. " * 30
        + "</p></body></html>"
    ).encode("cp1252")
    srv.routes["/cs"] = Route(
        body, headers={"Content-Type": "text/html; charset=base64"}
    )
    assert "It’s fine." in get(srv, "/cs", snap).text


# --- Review round 3 ----------------------------------------------------------


def test_deadline_covers_slow_headers_then_stalled_body(srv, snap, monkeypatch):
    monkeypatch.setattr(fetch_mod.http, "ATTEMPTS", 1)
    srv.routes["/stall"] = Route(
        b"x" * 10, headers={"Content-Type": HTML}, delay=0.2, drip=3
    )
    start = time.monotonic()
    e = err(srv, "/stall", snap, total_timeout=0.3, read_timeout=5)
    assert e.kind == "timeout"
    assert time.monotonic() - start < 0.5


def test_pdf_parse_leaves_pypdf_log_level_alone():
    import logging

    from cmprp.fetch.text import pdf_to_text

    logger = logging.getLogger("pypdf")
    old = logger.level
    logger.setLevel(logging.WARNING)
    try:
        with pytest.raises(FetchError):
            pdf_to_text(b"%PDF-1.4 broken", "u")
        assert logger.level == logging.WARNING
    finally:
        logger.setLevel(old)
