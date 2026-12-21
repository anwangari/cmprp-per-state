"""Polite HTTP download: identifying user agent, redirects, retries, size caps."""

import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from itertools import chain
from urllib.parse import urljoin

import httpx

from .errors import FetchError

try:
    _VERSION = version("cmprp")
except PackageNotFoundError:
    _VERSION = "0"
USER_AGENT = f"cmprp-fetcher/{_VERSION} (+https://github.com/anwangari/cmprp-per-state)"

CONNECT_TIMEOUT = 10
READ_TIMEOUT = 30
TOTAL_TIMEOUT = 60
ATTEMPTS = 3
BACKOFF = (1, 2)
MAX_REDIRECTS = 10
MAX_HTML_BYTES = 5 * 1024 * 1024
MAX_PDF_BYTES = 25 * 1024 * 1024


@dataclass
class Download:
    final_url: str
    content_type: str  # media type only, e.g. "text/html"
    charset: str | None  # from the Content-Type header
    body: bytes
    is_pdf: bool


def read_limited(
    chunks: Iterable[bytes], limit: int, url: str, deadline: float | None
) -> bytes:
    """Read the body, stopping as soon as it passes `limit` bytes."""
    parts: list[bytes] = []
    size = 0
    for chunk in chunks:
        parts.append(chunk)
        size += len(chunk)
        if size > limit:
            raise FetchError("too_large", url)
        if deadline is not None and time.monotonic() > deadline:
            raise FetchError("timeout", url)
    return b"".join(parts)


def _split_content_type(header: str) -> tuple[str, str | None]:
    media, _, params = header.partition(";")
    charset = None
    for part in params.split(";"):
        key, _, value = part.strip().partition("=")
        if key.lower() == "charset":
            charset = value.strip().strip("\"'") or None
    return media.strip().lower(), charset


def _status_error(status: int, url: str) -> FetchError | None:
    if status == 404:
        return FetchError("http_404", url)
    if 400 <= status < 500:
        return FetchError("http_4xx", url)
    if status >= 500:
        return FetchError("http_5xx", url)
    return None


def _attempt(client: httpx.Client, url: str, total: float) -> Download:
    deadline = time.monotonic() + total
    current, hops = url, 0
    while True:
        if time.monotonic() > deadline:
            raise FetchError("timeout", url)
        with client.stream("GET", current) as resp:
            if resp.is_redirect and resp.headers.get("location"):
                if hops >= MAX_REDIRECTS:
                    raise FetchError("redirect_loop", url)
                hops += 1
                current = urljoin(str(resp.url), resp.headers["location"])
                continue
            error = _status_error(resp.status_code, url)
            if error is None and not resp.is_success:
                error = FetchError("http_4xx", url)  # 3xx without Location
            if error:
                raise error
            media, charset = _split_content_type(resp.headers.get("content-type", ""))
            chunks = resp.iter_bytes()
            first = next(chunks, b"")
            is_pdf = media == "application/pdf" or first.startswith(b"%PDF")
            limit = MAX_PDF_BYTES if is_pdf else MAX_HTML_BYTES
            body = read_limited(chain([first], chunks), limit, url, deadline)
            return Download(
                str(resp.url),
                "application/pdf" if is_pdf else media,
                charset,
                body,
                is_pdf,
            )


def download(
    url: str,
    *,
    backoff: Sequence[float] = BACKOFF,
    connect_timeout: float = CONNECT_TIMEOUT,
    read_timeout: float = READ_TIMEOUT,
    total_timeout: float = TOTAL_TIMEOUT,
) -> Download:
    timeout = httpx.Timeout(read_timeout, connect=connect_timeout)
    headers = {"User-Agent": USER_AGENT}
    last: FetchError | None = None
    with httpx.Client(
        timeout=timeout, headers=headers, follow_redirects=False
    ) as client:
        for attempt in range(ATTEMPTS):
            if attempt:
                time.sleep(
                    backoff[min(attempt - 1, len(backoff) - 1)] if backoff else 0
                )
            try:
                return _attempt(client, url, total_timeout)
            except FetchError as exc:
                if exc.kind not in ("http_5xx", "timeout", "connect"):
                    raise
                last = exc
            except httpx.TimeoutException:
                last = FetchError("timeout", url)
            except httpx.HTTPError:
                last = FetchError("connect", url)
    assert last is not None
    raise last
