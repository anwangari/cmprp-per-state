"""Turn HTML or PDF bytes into clean text, and list linked PDFs."""

import logging
import re
from io import BytesIO
from urllib.parse import urldefrag, urljoin, urlparse

from bs4 import BeautifulSoup
from pypdf import PdfReader

from .errors import FetchError

BLOCK = "\ue000"
BLOCK_TAGS = [
    "address",
    "article",
    "aside",
    "blockquote",
    "body",
    "br",
    "dd",
    "details",
    "div",
    "dl",
    "dt",
    "fieldset",
    "figcaption",
    "figure",
    "footer",
    "form",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "hr",
    "li",
    "main",
    "nav",
    "ol",
    "p",
    "pre",
    "section",
    "table",
    "tbody",
    "td",
    "tfoot",
    "th",
    "thead",
    "title",
    "tr",
    "ul",
]
DROP_TAGS = ("script", "style", "noscript", "template")
META_CHARSET = re.compile(
    rb"<meta[^>]+charset\s*=\s*[\"']?\s*([\w.:-]+)", re.IGNORECASE
)


def decode_html(body: bytes, header_charset: str | None) -> str:
    """Declared charset (header, then <meta>), else UTF-8. Bad bytes become U+FFFD."""
    meta = META_CHARSET.search(body[:4096])
    for name in (header_charset, meta.group(1).decode("ascii") if meta else None):
        if not name:
            continue
        try:
            return body.decode(name, errors="replace")
        except (LookupError, UnicodeError):  # unknown or non-text codec, e.g. base64
            continue
    return body.decode("utf-8", errors="replace")


def _join_blocks(raw: str) -> str:
    blocks = (" ".join(part.split()) for part in raw.split(BLOCK))
    return "\n\n".join(b for b in blocks if b)


def html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(DROP_TAGS):
        tag.decompose()
    for tag in soup.find_all(attrs={"hidden": True}):
        tag.decompose()
    for tag in soup.find_all(BLOCK_TAGS):
        tag.insert_before(BLOCK)
        tag.insert_after(BLOCK)
    return _join_blocks(soup.get_text())


def linked_pdfs(html: str, base_url: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    base = base_url
    base_tag = soup.find("base", href=True)
    if base_tag:
        try:
            base = urljoin(base_url, base_tag["href"].strip())
        except ValueError:
            pass
    seen: dict[str, None] = {}
    for a in soup.find_all("a", href=True):
        try:
            url, _ = urldefrag(urljoin(base, a["href"].strip()))
            is_pdf = urlparse(url).path.lower().endswith(".pdf")
        except ValueError:
            continue
        if is_pdf:
            seen.setdefault(url)
    return list(seen)


def pdf_to_text(body: bytes, url: str) -> str:
    logging.getLogger("pypdf").setLevel(
        logging.CRITICAL
    )  # it warns on stderr otherwise
    try:
        pages = [page.extract_text() or "" for page in PdfReader(BytesIO(body)).pages]
    except Exception as exc:
        raise FetchError("pdf_parse", url) from exc
    return "\n\n".join(filter(None, (" ".join(p.split()) for p in pages)))
