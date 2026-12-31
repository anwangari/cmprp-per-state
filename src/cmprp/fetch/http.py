"""Polite HTTP download: identifying user agent, redirects, retries, size caps."""

import socket
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import partial
from importlib.metadata import PackageNotFoundError, version
from itertools import chain
from typing import Any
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
MAX_ZIP_BYTES = 25 * 1024 * 1024
SNIFF_BYTES = 4
ZIP_STARTS = (b"PK\x03\x04", b"PK\x05\x06")  # the second is an empty ZIP


@dataclass
class Download:
    final_url: str
    content_type: str  # media type only, e.g. "text/html"
    charset: str | None  # from the Content-Type header
    body: bytes
    is_pdf: bool
    is_zip: bool = False


def read_limited(
    chunks: Iterable[bytes], limit: int, url: str, deadline: float | None
) -> bytes:
    """Read the body; more than `limit` bytes (limit + 1) raises too_large."""
    parts: list[bytes] = []
    size = 0
    for chunk in chunks:
        size += len(chunk)
        if size > limit:
            raise FetchError("too_large", url)
        parts.append(chunk)
        if deadline is not None and time.monotonic() > deadline:
            raise FetchError("timeout", url)
    return b"".join(parts)


def split_head(
    chunks: Iterator[bytes], size: int = SNIFF_BYTES
) -> tuple[bytes, Iterator[bytes]]:
    """Consume chunks until at least `size` bytes are buffered (or the body ends)."""
    head = b""
    for chunk in chunks:
        head += chunk
        if len(head) >= size:
            break
    return head, chunks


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


def _abort(sock: socket.socket) -> None:
    """Wake a blocked read. HTTPX closes the connection on exit."""
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _attempt(
    client: httpx.Client,
    sockets: list[socket.socket],
    url: str,
    total: float,
    read_timeout: float,
    connect_timeout: float,
) -> Download:
    """One attempt. A timer armed before the first request closes whatever is open at the deadline."""
    deadline = time.monotonic() + total
    expired = threading.Event()

    def trace(event: str, info: dict[str, Any]) -> None:
        # HTTPX exposes the socket before headers arrive, and replaces it on TLS.
        if event.endswith((".connect_tcp.complete", ".start_tls.complete")):
            sock = info["return_value"].get_extra_info("socket")
            if sock is not None:
                sockets.append(sock)
                if expired.is_set():
                    _abort(sock)

    def expire() -> None:
        expired.set()
        for sock in sockets.copy():
            _abort(sock)

    timer = threading.Timer(total, expire)
    timer.daemon = True
    timer.start()
    try:
        return _follow(
            client, url, deadline, read_timeout, connect_timeout, expired, trace
        )
    except FetchError:
        raise
    except Exception:
        if expired.is_set():
            raise FetchError("timeout", url) from None
        raise
    finally:
        timer.cancel()
        timer.join()


def _follow(
    client: httpx.Client,
    url: str,
    deadline: float,
    read_timeout: float,
    connect_timeout: float,
    expired: threading.Event,
    trace: Callable[[str, dict[str, Any]], None],
) -> Download:
    current, hops = url, 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or expired.is_set():
            raise FetchError("timeout", url)
        timeout = httpx.Timeout(
            min(read_timeout, remaining), connect=min(connect_timeout, remaining)
        )
        with client.stream(
            "GET", current, timeout=timeout, extensions={"trace": trace}
        ) as resp:
            if expired.is_set() or time.monotonic() >= deadline:
                raise FetchError("timeout", url)
            result = _handle(resp, url, hops, deadline, expired)
        if isinstance(result, str):
            current, hops = result, hops + 1
            continue
        return result


def _check_redirect(resp: httpx.Response, url: str) -> None:
    """Make Location absolute. An address that cannot be requested raises bad_redirect.

    Runs as a response hook: HTTPX parses Location itself before returning the response.
    """
    if not (resp.is_redirect and resp.headers.get("location")):
        return
    try:
        target = httpx.URL(urljoin(str(resp.url), resp.headers["location"]))
        usable = target.scheme in ("http", "https") and target.host
        target.raw_host.decode("ascii").encode("idna")  # as the socket module does
    except (httpx.InvalidURL, ValueError):  # IDNA errors are ValueErrors
        usable = False
    if not usable or (target.port or 0) > 65535:
        raise FetchError("bad_redirect", url)
    resp.headers["location"] = str(target)


def _handle(
    resp: httpx.Response,
    url: str,
    hops: int,
    deadline: float,
    expired: threading.Event,
) -> Download | str:
    """Return the next redirect URL, or the finished Download."""
    if resp.is_redirect and resp.headers.get("location"):
        if hops >= MAX_REDIRECTS:
            raise FetchError("redirect_loop", url)
        return resp.headers["location"]
    error = _status_error(resp.status_code, url)
    if error is None and not resp.is_success:
        error = FetchError("http_4xx", url)  # 3xx without Location
    if error:
        raise error
    media, charset = _split_content_type(resp.headers.get("content-type", ""))
    head, chunks = split_head(resp.iter_bytes())
    is_zip = head.startswith(ZIP_STARTS)
    is_pdf = not is_zip and (media == "application/pdf" or head.startswith(b"%PDF"))
    limit = MAX_PDF_BYTES if is_pdf else MAX_ZIP_BYTES if is_zip else MAX_HTML_BYTES
    body = read_limited(chain([head], chunks), limit, url, deadline)
    if expired.is_set():
        raise FetchError("timeout", url)
    content_type = "application/pdf" if is_pdf else media
    return Download(str(resp.url), content_type, charset, body, is_pdf, is_zip)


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
    # Redirects and retries can reuse any connection in this client’s pool.
    sockets: list[socket.socket] = []
    last: FetchError | None = None
    with httpx.Client(
        timeout=timeout,
        headers=headers,
        follow_redirects=False,
        event_hooks={"response": [partial(_check_redirect, url=url)]},
    ) as client:
        for attempt in range(ATTEMPTS):
            if attempt:
                time.sleep(
                    backoff[min(attempt - 1, len(backoff) - 1)] if backoff else 0
                )
            try:
                return _attempt(
                    client, sockets, url, total_timeout, read_timeout, connect_timeout
                )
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
