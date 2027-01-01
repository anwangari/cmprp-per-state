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
AMOUNTS = ("funding_max", "funding_min")  # the smallest can rest on the cap
SMALLEST = 100  # below it: a percentage, a count or a piece of "$1 through $5 million"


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


# A cluster is a number with everything around it that could change its value. When
# in doubt it is longer: an amount is read only when it is the whole cluster.
_SCALES = ("hundred", "thousand", "million", "billion", "trillion", "k", "m", "mm")
_SCALES += ("mil", "bn", "bil", "grand")
_SCALE = rf"(?i:{'|'.join(_loose(word) for word in _SCALES)})s?(?![A-Za-z])\w*"
_PERCENT = rf"(?:[%\u00a2]|(?i:{_loose('percent|per[ -]cent')})(?![A-Za-z])\w*)"
_SIGN = rf"(?:[$\u00a3\u20ac\u00a5]|(?<!\w)(?i:{_loose('usd')}))"
_FRACTION = "[\u00bc-\u00be\u2150-\u215f\u2189]"
# Ends a cluster early: "$5,000. 25 homes" and "$5,000, 2026", not "$5,000, 250".
_SENTENCE_END = r"(?:(?<=,\d\d\d)|(?<=,\d\d\d\.\d\d))[.,)\]]+ (?=\d)(?!\d{3}(?!\d))"
# "Sept. 2nd, 2026". Not "may 1, 2026", "$May 1, 2026" or "May 1, 2026/27".
_MONTHS = "january february march april may june july august september october"
_MONTHS += " november december jan feb mar apr jun jul aug sep sept oct nov dec"
_DATE = (
    rf"(?<![\w$\u00a3\u20ac\u00a5])(?<![$\u00a3\u20ac\u00a5] )(?=[A-Z])"
    rf"(?i:{'|'.join(map(_loose, _MONTHS.split()))})(?:\.? |\.)"
    r"(?:0?[1-9]|[12][0-9]|3[01])(?i:st|nd|rd|th)?(?:, ?| )(?:19|20)[0-9][0-9]"
    r"(?![\w%$\u00a3\u20ac\u00a5]|[^\w\s]\d)"
)
_CLUSTER = re.compile(
    rf"{_DATE}|(?:{_SIGN} ?[.,]?|[.,]|(?<!\w)\w*?)\d\w*"
    rf"(?:(?!{_SENTENCE_END})[^\w$\u00a3\u20ac\u00a5]*"
    rf"(?:\d\w*|{_FRACTION}\w*|{_PERCENT}|{_SCALE}))*"
)
# "$1 to $5 million": the first number may be in millions too.
_SMALL = re.compile(rf"{_SIGN}? ?\d{{1,3}}(?:\.\d+)?")
_JOINED = re.compile(rf" ?(?:-+|,? ?(?i:{_loose('to|and|or')})) ?(?i:us)?")
_SCALED = re.compile(rf"(?<![A-Za-z]){_SCALE}")
_WHOLE = r"(?:0|[1-9][0-9]{0,2}(?:,[0-9]{3})+|[1-9][0-9]*)"
_SUM = re.compile(
    rf"(?:[$\u00a3\u20ac\u00a5]|(?i:usd))? ?(?:(?P<plain>{_WHOLE}(?:\.[0-9][0-9])?)"
    rf"|(?P<scaled>{_WHOLE}(?:\.[0-9]+)?)[ -](?P<scale>(?i:thousand|million)))"
)
# Numbers next to a sum that are surely no sum: "up to 2 awards of $5,000 in 2026".
# Any other number could be the minimum: "from 50 to $5,000", "from 50 U.S. dollars".
_THINGS = "awards|grants|projects|homes|facilities|applications|applicants|residents"
_COUNT = re.compile(
    rf"[0-9][0-9]?(?: (?i:(?:nursing )?(?:{_THINGS})|years|months|weeks|days)"
    r"|-(?i:year|month|week|day))(?![A-Za-z])"
    r"|1 (?i:award|grant|project|(?:nursing )?(?:home|facility))(?![A-Za-z])"
    r"(?! (?i:dollar|usd|fund|money|amount))"
)
_YEAR = re.compile(
    rf"(?<![A-Za-z])(?i:in|by|during|since|until|year|fy|{_MONTHS.replace(' ', '|')})"
    r"\.? (?P<year>(?:19|20)[0-9][0-9])(?=$|[.,;:)]|"
    r" (?!(?i:to|or|and|through|up|u\.? ?s|american|dollar|usd))[A-Za-z])"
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
    if wanted[0].isalnum():
        # A capital after the hyphen starts a new word: "function- This may include".
        cut = "" if wanted[0].isupper() else rf"(?<!{_LETTER}{_SPLIT})"
        pattern = rf"(?<!\w){cut}" + pattern
    if wanted[-1].isalnum():
        pattern += rf"(?!\w|{_SPLIT}[^A-Z])"
    return re.compile(pattern)


@lru_cache(maxsize=64)
def _clusters(comparable: str) -> list[tuple[int, int]]:
    clusters: list[tuple[int, int]] = []
    # The next cluster, seen from the end. "$1-" may be a cut of "$1-$5 million".
    follows, scaled = len(comparable), True
    for found in reversed(list(_CLUSTER.finditer(comparable))):
        start, end = found.span()
        joined = _JOINED.fullmatch(comparable, end, follows)
        if scaled and joined and _SMALL.fullmatch(found[0]):
            end = follows  # unreadable, and no quote can cut it off
        else:
            scaled = bool(_SCALED.search(found[0]))
        clusters.append((start, end))
        follows = start
    return clusters[::-1]


def find_quote(quote: str, text: str) -> str | None:
    """The page's own wording of a quote, on one line. None when it is not there, or
    only as a cut through a cluster."""
    pattern = _pattern(quote)
    page, spans = _comparable(text)
    found = pattern.search(page) if pattern else None
    while found and any(
        start < edge < end for start, end in _clusters(page) for edge in found.span()
    ):
        found = pattern.search(page, found.start() + 1)
    if not found:
        return None
    start, end = spans[found.start()][0], spans[found.end() - 1][1]
    return " ".join(text[start:end].split())


# Amounts


def _read_clusters(quote: str) -> list[tuple[str, Decimal | None]]:
    """Each cluster and its value. None when it cannot be read."""
    text = _comparable(quote)[0]
    clusters = [text[start:end].replace(_SPLIT, "") for start, end in _clusters(text)]
    return [(cluster, _value(cluster)) for cluster in clusters]


def _value(cluster: str) -> Decimal | None:
    found = _SUM.fullmatch(cluster)
    if not found:
        return None
    number = Decimal((found["plain"] or found["scaled"]).replace(",", ""))
    scale = (found["scale"] or "").lower()
    return number * {"": 1, "thousand": 1000, "million": 10**6}[scale]


def amounts(quote: str) -> set[Decimal]:
    """Every number that can be read, with "$1.5 million" as 1,500,000."""
    return {value for _, value in _read_clusters(quote) if value is not None}


def _supports_zero(lowest: list[str], highest: list[str], cap: Decimal | None) -> bool:
    """A minimum of 0 is stated, or only a cap is (the dictionary's rule), and no
    other sum could be the minimum."""

    def clear(quote: str) -> bool:
        text = _comparable(quote)[0]
        years = {found.span("year") for found in _YEAR.finditer(text)}
        for start, end in _clusters(text):
            cluster = text[start:end].replace(_SPLIT, "")
            value = _value(cluster)
            is_sum = not (
                (start, end) in years
                or re.fullmatch(_DATE, cluster)
                or (re.fullmatch("[0-9]+", cluster) and _COUNT.match(text, start))
            )
            at_cap = value is not None and cap is not None and value >= cap
            if is_sum and value != 0 and not at_cap:
                return False
        return True

    if cap is None:
        return any(0 in amounts(quote) and clear(quote) for quote in lowest)
    stated = any(amounts(quote) & {0, cap} for quote in lowest)
    return stated and all(map(clear, lowest + highest))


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
            cap = grant["funding_max"]
            cap = None if cap is None else Decimal(str(cap))
            supported = _supports_zero(quotes[field], quotes["funding_max"], cap)
        else:
            stated = any(value in amounts(quote) for quote in quotes[field])
            supported = stated and value >= SMALLEST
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
