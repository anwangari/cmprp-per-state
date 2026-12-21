"""Turn HTML or PDF bytes into clean text, and list linked PDFs."""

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
    """Declared charset (header, then <meta>), else UTF-8 with replacement."""
    candidates = [header_charset]
    meta = META_CHARSET.search(body[:4096])
    candidates.append(meta.group(1).decode("ascii") if meta else None)
    for name in candidates:
        if not name:
            continue
        try:
            return body.decode(name)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", errors="replace")


def _join_blocks(raw: str) -> str:
    blocks = (" ".join(part.split()) for part in raw.split(BLOCK))
    return "\n\n".join(b for b in blocks if b)


def html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(DROP_TAGS):
        tag.decompose()
    for tag in soup.find_all(BLOCK_TAGS):
        tag.insert_before(BLOCK)
        tag.insert_after(BLOCK)
    return _join_blocks(soup.get_text())


def linked_pdfs(html: str, base_url: str) -> list[str]:
    seen: dict[str, None] = {}
    for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        url, _ = urldefrag(urljoin(base_url, a["href"].strip()))
        if urlparse(url).path.lower().endswith(".pdf"):
            seen.setdefault(url)
    return list(seen)


def pdf_to_text(body: bytes, url: str) -> str:
    try:
        pages = [page.extract_text() or "" for page in PdfReader(BytesIO(body)).pages]
    except Exception as exc:
        raise FetchError("pdf_parse", url) from exc
    return "\n\n".join(filter(None, (" ".join(p.split()) for p in pages)))
