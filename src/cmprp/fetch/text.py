"""Turn HTML or PDF bytes into clean text, and list linked PDFs."""

import re
from collections.abc import Callable
from io import BytesIO
from urllib.parse import urldefrag, urljoin, urlparse

from bs4 import BeautifulSoup, Tag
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
MENU_TAGS, MENU_ROLES = {"nav", "header"}, {"navigation", "banner", "search"}
FOOTER_TAGS, FOOTER_ROLES = {"footer"}, {"contentinfo"}
SIDE_TAGS, SIDE_ROLES = {"aside", "address"}, {"complementary"}
CMP_TERM = re.compile(r"civil\s+mone(?:y|tary)\s+penalt(?:y|ies)", re.IGNORECASE)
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


def _parse(html: str) -> BeautifulSoup:
    """The page without scripts and hidden parts, with block edges marked."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(DROP_TAGS):
        tag.decompose()
    for tag in soup.find_all(attrs={"hidden": True}):
        tag.decompose()
    for tag in soup.find_all(BLOCK_TAGS):
        tag.insert_before(BLOCK)
        tag.insert_after(BLOCK)
    return soup


def html_to_text(html: str) -> str:
    return _join_blocks(_parse(html).get_text())


def _roles(tag: Tag) -> set[str]:
    return set(str(tag.get("role", "")).lower().split())


def _is_main(tag: Tag) -> bool:
    return tag.name == "main" or "main" in _roles(tag)


def _is_kind(tag: Tag, names: set[str], roles: set[str]) -> bool:
    if tag.name in ("html", "body") or _is_main(tag):
        return False
    return tag.name in names or bool(_roles(tag) & roles)


def _is_menu(tag: Tag) -> bool:
    names = MENU_TAGS
    if tag.find_parent(lambda t: t.name == "article" or _is_main(t)):
        names = {"nav"}  # a header in the content holds its title and dates
    return _is_kind(tag, names, MENU_ROLES)


def _is_footer(tag: Tag) -> bool:
    return _is_kind(tag, FOOTER_TAGS, FOOTER_ROLES)


def _is_side(tag: Tag) -> bool:
    return _is_kind(tag, SIDE_TAGS, SIDE_ROLES)


def _outermost(tags: list[Tag]) -> list[Tag]:
    ids = {id(tag) for tag in tags}
    return [t for t in tags if not any(id(parent) in ids for parent in t.parents)]


def _text_of(tags: list[Tag]) -> str:
    return _join_blocks(BLOCK.join(tag.get_text() for tag in tags))


def _take_out(soup: BeautifulSoup) -> tuple[list[Tag], list[Tag]]:
    """Delete the menus, then remove and return the sidebars and the footers.

    One that holds `main` stays: an unclosed tag can swallow the page.
    """

    def find(kind: Callable[[Tag], bool]) -> list[Tag]:
        return [tag for tag in soup.find_all(kind) if tag.find(_is_main) is None]

    for tag in find(_is_menu):
        tag.decompose()
    footers = [tag.extract() for tag in _outermost(find(_is_footer))]
    sides = [tag.extract() for tag in _outermost(find(_is_side))]
    return sides, footers


def _is_wrapped(main: Tag) -> bool:
    return any(main.find_parent(kind) for kind in (_is_menu, _is_footer, _is_side))


def main_text(html: str, min_chars: int) -> tuple[str, bool]:
    """Title, main text, then sidebars, addresses and footers: states put dates and
    contacts there.

    Empty when title and main text are shorter than `min_chars`, or when `main` is
    and it sits in a menu, sidebar or footer. The flag is True
    when only a menu, header or footer mentions civil money penalties: the text is
    then the full text.
    """
    soup = _parse(html)
    title = soup.find("title")
    heading = _text_of([title.extract()]) if title else ""
    sides, footers = _take_out(soup)
    mains = _outermost(soup.find_all(_is_main))
    articles = _outermost(soup.find_all("article"))
    body = _text_of([soup])
    for tags in (mains, articles if len(articles) == 1 else []):
        if len(text := _text_of(tags)) >= min_chars:
            body = text
            break
    if any(_is_wrapped(tag) for tag in mains):
        body = _text_of(mains)
        if len(body) < min_chars:
            return "", False
        for tag in mains:
            tag.extract()
        around = _take_out(soup)
        sides, footers = sides + around[0], footers + around[1]
    main = "\n\n".join(filter(None, (heading, body)))
    if len(main) < min_chars:
        return "", False
    main = "\n\n".join(filter(None, (main, _text_of(sides))))
    full = html_to_text(html)
    if CMP_TERM.search(full) and not CMP_TERM.search(main):
        return full, True
    return "\n\n".join(filter(None, (main, _text_of(footers)))), False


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
    try:
        pages = [page.extract_text() or "" for page in PdfReader(BytesIO(body)).pages]
    except Exception as exc:
        raise FetchError("pdf_parse", url) from exc
    return "\n\n".join(filter(None, (" ".join(p.split()) for p in pages)))
