"""Evidence stage: keep only what the saved pages say. No model and no file access."""

import re
import unicodedata
from collections.abc import Iterable, Iterator, Sequence
from decimal import Decimal
from functools import lru_cache
from typing import NamedTuple

from .build import CONTACTS
from .ids import normalize

UNPUBLISHED = {*CONTACTS, "application_contact"}  # until #11 checks them
AMOUNTS = (
    "funding_max",
    "funding_min",
)  # in this order: the smallest can rest on the cap


class Page(NamedTuple):
    url: str
    text: str


class Checked(NamedTuple):
    extraction: dict
    source_urls: dict[str, list[str]]  # one per grant, rule and evidence item
    drops: list[str]  # one reason per loss, never the value
    all_rejected: bool  # grants were proposed and none is left


# Finding a quote

_SPLIT = "\n"  # a hyphen and whitespace inside a word; other whitespace is a space
_LETTER = r"[^\W\d_]"
_HIDDEN = "\u00ad\u200b\u200c\u200d\u2060\ufeff"  # soft hyphen, zero-width characters
_PIECE = re.compile(
    rf"(?P<soft>\u00ad(?=[{_HIDDEN}]*\s))"  # may be a word split at a line end
    rf"|(?P<space>[{_HIDDEN}]*\s[\s{_HIDDEN}]*)"
    rf"|(?P<hidden>[{_HIDDEN}])"
    r"|.[\u0300-\u036f]*"
)
_JOIN = re.compile(rf"(?P<split>(?<={_LETTER})[-\u00ad] (?={_LETTER}))|\u00ad|.")
_LIGATURES = [chr(code) for code in range(0xFB00, 0xFB07)]
_SAME = str.maketrans(
    {
        **dict.fromkeys("\u2018\u2019\u201a\u201b\u2032", "'"),
        **dict.fromkeys("\u201c\u201d\u201e\u201f\u2033", '"'),
        **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"),
        **{char: unicodedata.normalize("NFKC", char) for char in _LIGATURES},
    }
)


def _loose(pattern: str) -> str:
    """Lets each word of a pattern be split."""
    return re.sub(rf"({_LETTER})(?={_LETTER})", rf"\1{_SPLIT}?", pattern)


def _words(*words: str) -> str:
    """Any of these words, whole or split. Every word looked for near a number is
    built here."""
    return rf"(?i:{'|'.join(map(_loose, words))})(?![A-Za-z0-9])"


_SCALES = {"thousand": 1000, "k": 1000, "million": 10**6, "m": 10**6}
_GAP = "(?: |- ?)?"  # before a scale word
_LONG = r"(?:(?<=,\d\d\d)|(?<=\d\d\d\d))"  # just after "5,000" or "5000"
_NOT_SCALE = rf"(?!{_LONG} (?i:[km])(?![A-Za-z0-9]))"  # "$5,000 M-F"
_OPEN_ENDED = rf"(?!{_LONG})(?<!\.\d)(?<!\.\d\d)"  # nothing yet shows where it ends
_SCALE = rf"{_NOT_SCALE}{_GAP}(?P<scale>{_words(*_SCALES)})"
_UNREAD_SCALE = _words("hundred", "billion", "trillion", "mil", "mm", "bn")
# A number cut short is another number: "$5" from "$5,000", "$5 000" or "$5 million".
_GROUP = r"\d{3}(?!\d|,\d)"
_NUMBER_ENDS = (
    rf"(?!\w|[.,']\d|(?: |- ){_GROUP}| ?[.,'] ?000(?!\d)| ?%"
    # "$5, 100", but not the next sentence in "$5,000. 100 homes".
    rf"|{_OPEN_ENDED} ?[.,'] ?{_GROUP}"
    rf"|{_NOT_SCALE}{_GAP}{_words(*_SCALES)}|{_GAP}{_UNREAD_SCALE}"
    # Part of a fraction or a date, unlike "$5,000/2 years".
    rf"|{_OPEN_ENDED}(?<!\d\d\d)(?:/\d| ?(?:\d/\d(?![\d/])|[\u00bc-\u00be])))"
)
_NUMBER_STARTS = (
    r"(?<!\w)(?<!\d[.,'])(?<!(?<!\d\d)\d/)"
    rf"(?!(?:(?<=\d )|(?<=\d[.,'] )|(?<=\d [.,'])|(?<=\d- )){_GROUP})"
)


@lru_cache(maxsize=64)
def _comparable(text: str) -> tuple[str, list[tuple[int, int]]]:
    """Normalized text, and where each of its characters stands in the original."""
    chars: list[str] = []
    spans: list[tuple[int, int]] = []
    for piece in _PIECE.finditer(text):
        if piece.lastgroup == "hidden":
            continue
        same = {"soft": "\u00ad", "space": " "}.get(piece.lastgroup or "")
        same = same or unicodedata.normalize("NFC", piece[0]).translate(_SAME)
        chars += same
        spans += [piece.span()] * len(same)
    joined: list[str] = []
    places: list[tuple[int, int]] = []
    for piece in _JOIN.finditer("".join(chars)):
        if piece[0] != "\u00ad":
            joined.append(_SPLIT if piece["split"] else piece[0])
            places.append((spans[piece.start()][0], spans[piece.end() - 1][1]))
    return "".join(joined), places


@lru_cache(maxsize=1024)
def _pattern(quote: str) -> re.Pattern | None:
    """Matches the quote as whole words and numbers. A split word also matches the
    joined and the hyphenated word, whichever side it is on."""
    wanted = _comparable(quote)[0].strip()
    if not re.search(r"\w", wanted):
        return None
    pattern = ""
    # Every second part is a hyphen inside a word.
    parts = re.split(rf"(?<={_LETTER})([-{_SPLIT}])(?={_LETTER})", wanted)
    for i, part in enumerate(parts):
        if i % 2:
            pattern += f"[-{_SPLIT}]" + ("?" if part == _SPLIT else "")
        else:
            pattern += _loose(re.escape(part))
    # Also with a sign around it: "$5," is a part of "$5, 000".
    if re.match(r"[^\w%]*\d", wanted):
        pattern = re.sub(r"\d", lambda m: _NUMBER_STARTS + m[0], pattern, count=1)
    elif wanted[0].isalnum():
        # A capital after the hyphen starts a new word: "function- This may include".
        cut = "" if wanted[0].isupper() else rf"(?<!{_LETTER}{_SPLIT})"
        pattern = rf"(?<!\w){cut}" + pattern
    if re.search(r"\d[^\w%]*$", wanted):
        last = max(m.end() for m in re.finditer(r"\d", pattern))
        pattern = pattern[:last] + _NUMBER_ENDS + pattern[last:]
    elif wanted[-1].isalnum():
        pattern += rf"(?!\w|{_SPLIT}[^A-Z])"
    return re.compile(pattern)


def find_quote(quote: str, text: str) -> str | None:
    """The page's own wording of a quote, on one line. None when it is not there."""
    pattern = _pattern(quote)
    page, spans = _comparable(text)
    found = pattern.search(page) if pattern else None
    if not found:
        return None
    start, end = spans[found.start()][0], spans[found.end() - 1][1]
    return " ".join(text[start:end].split())


# Amounts

_CURRENCY = rf"(?:[$\u20ac\u00a3]|\b{_words('usd')})"
_AMOUNT = re.compile(
    rf"(?P<sign>{_CURRENCY} ?)?{_NUMBER_STARTS}(?<![.,'])"
    r"(?P<whole>\d{1,3}(?:,\d{3})+|\d+)(?P<decimals>\.\d+)?"
    rf"(?:{_SCALE}|{_NUMBER_ENDS})"
    # "1,000 to $5,000" and "5,000 dollars" are money too.
    rf"(?P<money>(?= ?(?:-|{_words('to', 'and')}) ?{_CURRENCY})"
    rf"| ?{_words('dollars', 'dollar', 'usd')})?"
    rf"|(?P<unread>{_CURRENCY} ?[.,]?\d)"
)


def _read_amounts(quote: str) -> Iterator[tuple[Decimal | None, bool]]:
    """Each number a quote states, and whether it is clearly money. None for a number
    that cannot be read."""
    for found in _AMOUNT.finditer(_comparable(quote)[0]):
        scale = (found["scale"] or "").replace(_SPLIT, "").lower()
        decimals = found["decimals"] or ""
        money = scale or found["sign"] or found["unread"] or found["money"] is not None
        value = None
        # Without a scale word, "5.000" may be 5,000 written another way.
        if not found["unread"] and (scale or len(decimals) <= len(".00")):
            value = Decimal(found["whole"].replace(",", "") + decimals)
            value *= _SCALES.get(scale, 1)
        yield value, bool(money)


def amounts(quote: str) -> set[Decimal]:
    """Every number a quote states, with "$1.5 million" read as 1,500,000."""
    return {value for value, _ in _read_amounts(quote) if value is not None}


def _has_smaller_sum(quote: str, cap: Decimal) -> bool:
    """True for a sum between zero and the cap, and for one that cannot be read."""
    return any(
        money and (value is None or 0 < value < cap)
        for value, money in _read_amounts(quote)
    )


def _supports_zero(lowest: list[str], highest: list[str], cap: Decimal | None) -> bool:
    """A minimum of 0 is stated, or only a cap is (the dictionary's rule)."""
    limit = cap or Decimal(0)  # without a cap, no sum is known to be below it
    if any(0 in amounts(q) and not _has_smaller_sum(q, limit) for q in lowest):
        return True
    return any(cap in amounts(quote) for quote in lowest) and not any(
        _has_smaller_sum(quote, limit) for quote in lowest + highest
    )


# Checking an answer


def _locate(quote: str, pages: Sequence[Page]) -> tuple[str, str] | None:
    """The first page that holds the quote, and its wording there."""
    for page in pages:
        if found := find_quote(quote, page.text):
            return page.url, found
    return None


def _check_items(
    items: Iterable[dict],
    quote_key: str,
    pages: Sequence[Page],
    grant_count: int,
    drops: list[str],
) -> tuple[list[tuple[str, dict]], list[dict]]:
    """The items whose quote was found, each with its URL, and those not found."""
    found, missing = [], []
    for item in items:
        # The schema accepts 0.0 as an integer.
        links = [int(index) for index in item["opportunity_indexes"]]
        item = item | {"opportunity_indexes": links}
        if len(set(links)) < len(links) or any(i >= grant_count for i in links):
            drops.append("bad_grant_link")
        elif "requirement" in item and not normalize(item["requirement"]):
            drops.append("blank_rule")
        elif place := _locate(item[quote_key], pages):
            found.append((place[0], item | {quote_key: place[1]}))
        else:
            drops.append(f"{quote_key}_not_found")
            missing.append(item)
    return found, missing


def _check_fields(
    grants: list[dict], evidence: list[dict], missing: list[dict], drops: list[str]
) -> None:
    """Blank each value, except amounts, whose quotes were all missing."""

    def fields(items: list[dict]) -> set[tuple[int, str]]:
        # An item without links covers every grant.
        return {
            (index, item["field"])
            for item in items
            for index in item["opportunity_indexes"] or range(len(grants))
        }

    for index, field in sorted(fields(missing) - fields(evidence)):
        if field not in AMOUNTS and grants[index].get(field) is not None:
            grants[index][field] = None
            drops.append(f"{field}_not_supported")


def _check_amounts(
    index: int, grant: dict, evidence: list[dict], drops: list[str]
) -> None:
    """Blank each amount that no quote linked to this grant states."""
    quotes = {
        field: [
            item["quote"]
            for item in evidence
            if item["field"] == field and index in item["opportunity_indexes"]
        ]
        for field in AMOUNTS
    }
    for field in AMOUNTS:
        if grant[field] is None:
            continue
        value = Decimal(str(grant[field]))
        if field == "funding_min" and value == 0:
            cap = grant["funding_max"] and Decimal(str(grant["funding_max"]))
            supported = _supports_zero(quotes[field], quotes["funding_max"], cap)
        else:
            supported = any(value in amounts(quote) for quote in quotes[field])
        if not supported:
            grant[field] = None
            drops.append(f"{field}_not_supported")


def _kept_grants(
    grants: list[dict], linked: set[int], drops: list[str]
) -> dict[int, int]:
    """New position of each grant to keep. The build rejects a repeated title."""
    kept: dict[int, int] = {}
    titles: set[str] = set()
    for index, grant in enumerate(grants):
        title = normalize(grant["title"] or "")
        if not title:
            drops.append("grant_without_title")
        elif index not in linked:
            drops.append("grant_without_quote")
        elif title in titles:
            drops.append("repeated_grant")
        else:
            kept[index] = len(kept)
            titles.add(title)
    return kept


def _relink(
    items: list[tuple[str, dict]], kept: dict[int, int], drops: list[str]
) -> list[tuple[str, dict]]:
    """Renumber the links. A rule of dropped grants must not become a general one."""
    relinked = []
    for url, item in items:
        old = item["opportunity_indexes"]
        new = [kept[index] for index in old if index in kept]
        if old and not new:
            drops.append("item_of_dropped_grant")
        else:
            relinked.append((url, item | {"opportunity_indexes": new}))
    return relinked


def _grant_url(index: int, items: list[tuple[str, dict]], default: str) -> str:
    """The page of the grant's title quote, else of its first quote."""
    linked = [
        (item.get("field") != "title", url)
        for url, item in items
        if index in item["opportunity_indexes"]
    ]
    return min(linked, key=lambda pair: pair[0], default=(True, default))[1]


def check_answer(answer: dict, pages: Sequence[Page]) -> Checked:
    """Drop or blank what the pages do not support. `answer` itself stays as it is.

    `pages` starts with the program page.
    """
    drops = ["federal_cap" for _ in answer["federal_caps"]]
    grants = [
        grant | {"application_contact": None} for grant in answer["opportunities"]
    ]
    count = len(grants)
    rules, _ = _check_items(
        answer["requirements"], "evidence_quote", pages, count, drops
    )
    published = [e for e in answer["evidence"] if e["field"] not in UNPUBLISHED]
    evidence, missing = _check_items(published, "quote", pages, count, drops)
    quotes = [item for _, item in evidence]
    _check_fields(grants, quotes, missing, drops)
    for index, grant in enumerate(grants):
        _check_amounts(index, grant, quotes, drops)

    linked = {i for _, item in rules + evidence for i in item["opportunity_indexes"]}
    kept = _kept_grants(grants, linked, drops)
    rules, evidence = _relink(rules, kept, drops), _relink(evidence, kept, drops)
    extraction = {
        "opportunities": [grants[index] for index in kept],
        "requirements": [item for _, item in rules],
        "state": answer["state"] | dict.fromkeys(CONTACTS),
        "evidence": [item for _, item in evidence],
        "federal_caps": [],
    }
    urls = {
        "opportunities": [
            _grant_url(index, evidence + rules, pages[0].url) for index in kept.values()
        ],
        "requirements": [url for url, _ in rules],
        "evidence": [url for url, _ in evidence],
    }
    return Checked(extraction, urls, drops, bool(grants) and not kept)
