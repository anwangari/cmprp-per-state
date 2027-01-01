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


def _holds_main(tag: Tag) -> bool:
    wraps = _is_menu(tag) or _is_footer(tag) or _is_side(tag)
    return wraps and tag.find(_is_main) is not None


def _take_out(soup: BeautifulSoup) -> tuple[list[Tag], list[Tag]]:
    """Delete the menus, then remove and return the sidebars and the footers.

    One that holds `main` stays: an unclosed tag can swallow the page.
    """

    def find(kind: Callable[[Tag], bool]) -> list[Tag]:
        return [tag for tag in soup.find_all(kind) if not _holds_main(tag)]

    for tag in find(_is_menu):
        tag.decompose()
    footers = [tag.extract() for tag in _outermost(find(_is_footer))]
    sides = [tag.extract() for tag in _outermost(find(_is_side))]
    return sides, footers


def _free_main(soup: BeautifulSoup) -> bool:
    """Move every `main` out of the menu, sidebar or footer that holds it."""
    found = False
    while wrapper := soup.find(_holds_main):
        found = True
        for main in _outermost(wrapper.find_all(_is_main)):
            wrapper.insert_before(BLOCK, main.extract(), BLOCK)
    return found


def _is_page_title(tag: Tag) -> bool:
    return tag.name == "title" and tag.find_parent("svg") is None


def main_text(html: str, min_chars: int) -> tuple[str, str | None]:
    """The text to keep, and the strongest place that mentions civil money penalties.

    The text is the title and main part, then sidebars, addresses and footers: states
    put dates and contacts there. It is empty when title and main part are shorter
    than `min_chars`, or when `main` is and it sits in a menu, sidebar or footer.

    The place is `main` (title or main part), `side` (sidebar or address), `menu`
    (anywhere else: the text is then the full text) or None.
    """
    soup = _parse(html)
    title = soup.find(_is_page_title)
    heading = _text_of([title.extract()]) if title else ""
    all_sides = soup.find_all(_is_side)  # judged now: the steps below move tags
    own_sides = {
        id(tag)
        for tag in all_sides
        if not (tag.find_parent(_is_menu) or tag.find_parent(_is_footer))
    }
    sides, footers = _take_out(soup)
    was_held = _free_main(soup)
    around = _take_out(soup)
    sides, footers = sides + around[0], footers + around[1]
    mains = _outermost(soup.find_all(_is_main))
    articles = _outermost(soup.find_all("article"))
    body = _text_of([soup])
    for tags in (mains, articles if len(articles) == 1 else []):
        if len(text := _text_of(tags)) >= min_chars:
            body = text
            break
    if was_held:
        body = _text_of(mains)
        if len(body) < min_chars:
            return "", None
    main = "\n\n".join(filter(None, (heading, body)))
    if len(main) < min_chars:
        return "", None
    text = "\n\n".join(filter(None, (main, _text_of(sides), _text_of(footers))))
    if CMP_TERM.search(main):
        return text, "main"
    if CMP_TERM.search(_text_of([tag for tag in sides if id(tag) in own_sides])):
        return text, "side"
    full = html_to_text(html)
    return (full, "menu") if CMP_TERM.search(full) else (text, None)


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
