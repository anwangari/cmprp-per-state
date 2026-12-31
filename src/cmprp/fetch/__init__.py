"""Fetch stage: download a page, return clean text and a saved snapshot (SPEC F1)."""

import logging
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256 as _sha256
from pathlib import Path

from . import http
from .errors import FetchError
from .render import Rendered, render_with_browser
from .snapshot import (
    DEFAULT_SNAPSHOT_DIR,
    copy_snapshot_to_fixture,
    new_snapshot_folder,
    write_snapshot,
)
from .text import decode_html, html_to_text, linked_pdfs, pdf_to_text
from .unzip import unzip_pdf

__all__ = [
    "FetchError",
    "PageResult",
    "copy_snapshot_to_fixture",
    "fetch_page",
    "render_with_browser",
]

log = logging.getLogger(__name__)
MIN_TEXT_CHARS = 200


@dataclass
class PageResult:
    url: str
    final_url: str
    content_type: str
    method: str  # http | browser | pdf
    text: str
    sha256: str
    fetched_at: str
    snapshot_path: Path
    linked_pdfs: list[str]


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _render(renderer: Callable[[str], str | Rendered], url: str) -> Rendered | None:
    """Run the renderer; any failure keeps the HTTP text. Logs no URL (may hold personal data)."""
    try:
        out = renderer(url)
    except Exception as exc:  # noqa: BLE001 - browser missing or crashed
        log.warning("render failed: %s", type(exc).__name__)
        return None
    rendered = out if isinstance(out, Rendered) else Rendered(out)
    if rendered.status is not None and rendered.status >= 400:
        log.warning("render rejected: status %s", rendered.status)
        return None
    return rendered


def fetch_page(
    url: str,
    *,
    snapshot_dir: Path | None = None,
    always_render: bool = False,
    renderer: Callable[[str], str | Rendered] | None = render_with_browser,
    backoff: Sequence[float] = http.BACKOFF,
    connect_timeout: float = http.CONNECT_TIMEOUT,
    read_timeout: float = http.READ_TIMEOUT,
    total_timeout: float = http.TOTAL_TIMEOUT,
) -> PageResult:
    """Fetch `url`; raise only FetchError. `renderer` and timings are injectable for tests.

    With `always_render`, HTML that the browser cannot render is `empty`.
    For a ZIP, the part of `url` after `#` names the PDF to read in it.
    """
    dl = http.download(
        url,
        backoff=backoff,
        connect_timeout=connect_timeout,
        read_timeout=read_timeout,
        total_timeout=total_timeout,
    )
    if dl.is_zip:
        dl = unzip_pdf(dl, url)
    raw_name = "page.pdf" if dl.is_pdf else "page.html"
    files = {raw_name: dl.body}
    final_url, links = dl.final_url, []
    if dl.is_pdf:
        method, text = "pdf", pdf_to_text(dl.body, url)
        if not text:
            raise FetchError("empty", url)
    else:
        html = decode_html(dl.body, dl.charset)
        method, text = "http", html_to_text(html)
        if always_render:
            text = ""  # never fall back to the plain page
        if len(text) < MIN_TEXT_CHARS and renderer is not None:
            rendered = _render(renderer, dl.final_url)
            rendered_text = html_to_text(rendered.html) if rendered else ""
            if rendered and len(rendered_text) > len(text):
                method, text, html = "browser", rendered_text, rendered.html
                final_url = rendered.final_url or final_url
                files["rendered.html"] = html.encode("utf-8")
        if len(text) < MIN_TEXT_CHARS:
            raise FetchError("empty", url)
        links = linked_pdfs(html, final_url)
    files["text.txt"] = text.encode("utf-8")
    fetched_at = _now()
    result = PageResult(
        url=url,
        final_url=final_url,
        content_type=dl.content_type,
        method=method,
        text=text,
        sha256=_sha256(text.encode("utf-8")).hexdigest(),
        fetched_at=fetched_at,
        snapshot_path=Path(),
        linked_pdfs=links,
    )
    try:
        folder = new_snapshot_folder(
            snapshot_dir or DEFAULT_SNAPSHOT_DIR, url, fetched_at, dl.body
        )
        result.snapshot_path = folder
        meta = {k: v for k, v in asdict(result).items() if k != "text"}
        meta["snapshot_path"] = str(folder)
        write_snapshot(folder, files, meta)
    except OSError as exc:
        raise FetchError("snapshot_write", url) from exc
    return result
