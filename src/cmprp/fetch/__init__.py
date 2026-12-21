"""Fetch stage: download a page, return clean text and a saved snapshot (SPEC F1)."""

import logging
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256 as _sha256
from pathlib import Path

from . import http
from .errors import FetchError
from .render import render_with_browser
from .snapshot import (
    DEFAULT_SNAPSHOT_DIR,
    copy_snapshot_to_fixture,
    snapshot_folder,
    write_snapshot,
)
from .text import decode_html, html_to_text, linked_pdfs, pdf_to_text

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


def _render(renderer: Callable[[str], str], url: str) -> str | None:
    try:
        return renderer(url)
    except Exception as exc:  # noqa: BLE001 - browser missing or crashed: keep HTTP text
        log.warning("render failed for %s: %s", url, exc)
        return None


def fetch_page(
    url: str,
    *,
    snapshot_dir: Path | None = None,
    renderer: Callable[[str], str] | None = render_with_browser,
    backoff: Sequence[float] = http.BACKOFF,
    connect_timeout: float = http.CONNECT_TIMEOUT,
    read_timeout: float = http.READ_TIMEOUT,
    total_timeout: float = http.TOTAL_TIMEOUT,
) -> PageResult:
    """Fetch `url`; raise only FetchError. `renderer` and timings are injectable for tests."""
    dl = http.download(
        url,
        backoff=backoff,
        connect_timeout=connect_timeout,
        read_timeout=read_timeout,
        total_timeout=total_timeout,
    )
    raw, raw_name, links = dl.body, "page.html", []
    if dl.is_pdf:
        method, text, raw_name = "pdf", pdf_to_text(dl.body, url), "page.pdf"
        if not text:
            raise FetchError("empty", url)
    else:
        html = decode_html(dl.body, dl.charset)
        method, text = "http", html_to_text(html)
        if len(text) < MIN_TEXT_CHARS and renderer is not None:
            rendered = _render(renderer, dl.final_url)
            rendered_text = html_to_text(rendered) if rendered else ""
            if len(rendered_text) > len(text):
                method, text, html = "browser", rendered_text, rendered or ""
                raw = html.encode("utf-8")
        if len(text) < MIN_TEXT_CHARS:
            raise FetchError("empty", url)
        links = linked_pdfs(html, dl.final_url)
    fetched_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = PageResult(
        url=url,
        final_url=dl.final_url,
        content_type=dl.content_type,
        method=method,
        text=text,
        sha256=_sha256(text.encode("utf-8")).hexdigest(),
        fetched_at=fetched_at,
        snapshot_path=Path(),
        linked_pdfs=links,
    )
    folder = snapshot_folder(snapshot_dir or DEFAULT_SNAPSHOT_DIR, url, fetched_at)
    result.snapshot_path = folder
    meta = {k: v for k, v in asdict(result).items() if k != "text"}
    meta["snapshot_path"] = str(folder)
    write_snapshot(folder, raw, raw_name, text, meta)
    return result
