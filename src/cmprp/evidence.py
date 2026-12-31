"""Evidence stage: keep only what the saved pages say. No model and no file access."""

import re
import unicodedata
from collections.abc import Iterable, Sequence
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


# Finding a quote

_SPLIT = "\n"  # stands for a hyphen at a line end; other whitespace becomes a space
_LETTER = r"[^\W\d_]"
_HIDDEN = "\u00ad\u200b\u200c\u200d\u2060\ufeff"  # soft hyphen, zero-width characters
_PIECE = re.compile(
    rf"(?P<split>(?<={_LETTER})[-\u2010\u00ad][^\S\n]*\n\s*(?={_LETTER}))"
    rf"|(?P<space>[{_HIDDEN}]*\s[\s{_HIDDEN}]*)"
    rf"|(?P<hidden>[{_HIDDEN}])"
    r"|.[\u0300-\u036f]*"
)
_LIGATURES = [chr(code) for code in range(0xFB00, 0xFB07)]
_SAME = str.maketrans(
    {
        **dict.fromkeys("\u2018\u2019\u201a\u201b\u2032", "'"),
        **dict.fromkeys("\u201c\u201d\u201e\u201f\u2033", '"'),
        **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"),
        **{char: unicodedata.normalize("NFKC", char) for char in _LIGATURES},
    }
)
# A number cut short is another number: "$5" from "$5,000" or "$5 million".
_NUMBER_ENDS = r"(?!\w|[.,]\d|\s?%|\s?(?i:thousand|million|billion)\b)"


@lru_cache(maxsize=64)
def _comparable(text: str) -> tuple[str, list[tuple[int, int]]]:
    """Normalized text, and where each of its characters stands in the original."""
    chars: list[str] = []
    spans: list[tuple[int, int]] = []
    for piece in _PIECE.finditer(text):
        if piece.lastgroup == "hidden":
            continue
        if piece.lastgroup:
            same = _SPLIT if piece.lastgroup == "split" else " "
        else:
            same = unicodedata.normalize("NFC", piece[0]).translate(_SAME)
        chars += same
        spans += [piece.span()] * len(same)
    return "".join(chars), spans


@lru_cache(maxsize=1024)
def _pattern(quote: str) -> re.Pattern | None:
    """Matches the quote as whole words and numbers, also across a line-end hyphen."""
    wanted = _comparable(quote)[0].strip()
    if not re.search(r"\w", wanted):
        return None
    pattern = ""
    # Every second part is a hyphen inside a word, maybe with the space of a line end.
    parts = re.split(rf"(?<={_LETTER})(- ?|{_SPLIT})(?={_LETTER})", wanted)
    for i, part in enumerate(parts):
        if i % 2:
            pattern += f"(?:{re.escape(part)}|{_SPLIT})"
        else:
            between = rf"({_LETTER})(?={_LETTER})"
            pattern += re.sub(between, rf"\1{_SPLIT}?", re.escape(part))
    first, last = wanted[0], wanted[-1]
    if first.isdigit():
        pattern = r"(?<!\w)(?<!\d[.,])" + pattern
    elif first.isalnum():
        pattern = rf"(?<!\w)(?<!{_LETTER}{_SPLIT})" + pattern
    elif first in ".,":
        pattern = r"(?<!\d)" + pattern
    if last.isdigit():
        pattern += _NUMBER_ENDS
    elif last.isalnum():
        pattern += rf"(?!\w|{_SPLIT})"
    elif last in ".,":
        pattern += r"(?!\d)"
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

_AMOUNT = re.compile(
    r"(?<![\w.,])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?"
    rf"(?:\s?(?i:(thousand|million))\b|(?i:([km]))\b|{_NUMBER_ENDS})"
)
_SCALES = {"": 1, "thousand": 1000, "k": 1000, "million": 10**6, "m": 10**6}


def amounts(quote: str) -> set[Decimal]:
    """Every number a quote states, with "$1.5 million" read as 1,500,000."""
    return {
        Decimal(whole.replace(",", "") + cents) * _SCALES[(word or letter).lower()]
        for whole, cents, word, letter in _AMOUNT.findall(quote)
    }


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
    for field in AMOUNTS:
        if grant[field] is None:
            continue
        accepted = {Decimal(str(grant[field]))}
        # The dictionary: 0 when only a cap is given.
        if field == "funding_min" and accepted == {0} and grant["funding_max"]:
            accepted.add(Decimal(str(grant["funding_max"])))
        quotes = [
            item["quote"]
            for item in evidence
            if item["field"] == field and index in item["opportunity_indexes"]
        ]
        if not any(accepted & amounts(quote) for quote in quotes):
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
    return Checked(extraction, urls, drops)
