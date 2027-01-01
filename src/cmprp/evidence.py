"""Evidence stage: keep only what the saved pages say. No model and no file access."""

import re
import unicodedata
from collections.abc import Iterable, Sequence
from decimal import Decimal
from functools import lru_cache
from typing import NamedTuple

from .build import CONTACTS
from .ids import normalize
from .people import Offices, is_web_address, one_line, readings, whole
from .registry import STATE_NAMES

CONTACT, PHONE = "application_contact", "contact_phone"
AMOUNTS = ("funding_max", "funding_min")  # the smallest can rest on the cap
SMALLEST = 100  # below it: a percentage, a count or a piece of "$1 through $5 million"


class Page(NamedTuple):
    url: str
    text: str


class Checked(NamedTuple):
    extraction: dict
    # One per grant, rule and evidence item. `state` is one URL, if there is one.
    source_urls: dict[str, list[str] | str]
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
# "62761 (217) 555-0100": a phone number and the postcode before it end where
# their format ends.
_ALONE = r"(?<![\w$\u00a3\u20ac\u00a5.,/+-])(?<![$\u00a3\u20ac\u00a5] )"
_NUMBER = (
    r"(?:(?:\+?1[-. ])?(?:\([2-9][0-9]{2}\) ?|[2-9][0-9]{2}(?:[-.] ?| ?))"
    r"[2-9][0-9]{2}(?:[-.] ?| ?)[0-9]{4}|[2-9][0-9]{2}- ?[0-9]{4})"
    r"(?: ?(?i:x|ext\.?|extension) ?[0-9]{1,5})?"
)
_ENDS = r"(?![\w%$\u00a3\u20ac\u00a5]|[^\w\s]\d)"
# A bare number after a phone number belongs to it: "217-555-0100 #1234". Not a sum
# with a sign, a second phone number, or a street: "217-555-0100 5 Elm Street".
# Words of an extension may stand between: "Ext. No. 1234", "extn. 1234", "press 2".
_EXTENSION = (
    rf"(?:(?i:x|{_loose('ext')}[a-z{_SPLIT}]*|no|nos|nr|num|{_loose('number')}|opt"
    rf"|{_loose('option|press|dial|then|or|line|code|pin|mailbox|voicemail')})"
    r"[^\w$\u00a3\u20ac\u00a5]*)"
)
_MORE = (
    rf"(?:(?!\W*{_NUMBER}{_ENDS})(?!,? [0-9]+[A-Za-z]?(?!\w) [A-Z])"
    rf"[^\w$\u00a3\u20ac\u00a5]*{_EXTENSION}{{0,4}}(?<!\d)"
    r"[0-9]\w*(?:[.,][0-9]+)*)"
)
_PHONE = rf"{_NUMBER}{_MORE}*{_ENDS}"
_POSTCODE = rf"[0-9]{{5}}(?:-[0-9]{{4}})?(?=,? {_PHONE})"
# A postcode is no sum. A quote may not start with one: it would look like a sum.
_IN_STATE = re.compile(
    rf"(?<!\w)(?:{'|'.join(map(_loose, [*STATE_NAMES.values(), *STATE_NAMES]))})"
    r"[.,]? (?=[0-9]{5}(?:-[0-9]{4})?(?!\w))"
)
_BEFORE_PHONE = re.compile(_POSTCODE)
_NO_AMOUNT = re.compile(rf"{_PHONE}|{_POSTCODE}")
_CLUSTER = re.compile(
    rf"{_DATE}|{_ALONE}(?:{_PHONE}|{_POSTCODE})|(?:{_SIGN} ?[.,]?|[.,]|(?<!\w)\w*?)\d\w*"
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


@lru_cache(maxsize=64)
def _postcodes(comparable: str) -> set[int]:
    """Where the postcodes start: after a state, or before a phone number."""
    after_state = {found.end() for found in _IN_STATE.finditer(comparable)}
    before_phone = {
        start
        for start, _ in _clusters(comparable)
        if _BEFORE_PHONE.match(comparable, start)
    }
    return after_state | before_phone


def find_quote(quote: str, text: str) -> str | None:
    """The page's own wording of a quote, on one line. None when it is not there, or
    only as a cut through a cluster."""
    pattern = _pattern(quote)
    page, spans = _comparable(text)
    found = pattern.search(page) if pattern else None
    while found and (
        found.start() in _postcodes(page)
        or any(
            start < edge < end
            for start, end in _clusters(page)
            for edge in found.span()
        )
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
    read = []
    for start, end in _clusters(text):
        cluster = text[start:end].replace(_SPLIT, "")
        no_sum = start in _postcodes(text) or _NO_AMOUNT.fullmatch(cluster)
        read.append((cluster, None if no_sum else _value(cluster)))
    return read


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
    offices: Offices,
    drops: list[str],
) -> tuple[list[tuple[str, dict]], list[dict]]:
    """The items whose quote was found, each with its URL, and those whose quote
    was not found or shows a person."""
    found, missing = [], []
    for item in items:
        # The schema accepts 0.0 as an integer.
        links = [int(index) for index in item["opportunity_indexes"]]
        item = item | {"opportunity_indexes": links}
        if len(set(links)) < len(links) or any(i >= grant_count for i in links):
            drops.append("bad_grant_link")
        elif "requirement" in item and not normalize(item["requirement"]):
            drops.append("blank_rule")
        elif offices.shows_person(item.get("requirement", "")):
            drops.append("person_in_rule")
        elif not (place := _locate(item[quote_key], pages)):
            drops.append(f"{quote_key}_not_found")
            missing.append(item)
        # A contact quote is checked with its value, further down.
        elif item.get("field") != CONTACT and offices.shows_person(place[1]):
            drops.append(f"person_in_{quote_key}")
            missing.append(item)
        else:
            found.append((place[0], item | {quote_key: place[1]}))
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


def supports_amount(grant: dict, field: str, quotes: dict[str, list[str]]) -> bool:
    """Do the quotes of a grant, by field, state this amount of it?"""
    value = Decimal(str(grant[field]))
    if field == "funding_min" and value == 0:
        cap = grant["funding_max"]
        cap = None if cap is None else Decimal(str(cap))
        return _supports_zero(quotes[field], quotes["funding_max"], cap)
    return value >= SMALLEST and any(value in amounts(q) for q in quotes[field])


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
        if grant[field] is not None and not supports_amount(grant, field, quotes):
            grant[field] = None
            drops.append(f"{field}_not_supported")


# Contacts and names


def contact_loss(quote: str, value: str | None, offices: Offices) -> str | None:
    """Why a contact quote that is on a page cannot be kept with this value."""
    # The value is checked elsewhere: "5 Elm Dr. Exampleville" is no doctor.
    lines = [one_line(reading) for reading in readings(quote)]
    rest = [whole(value).sub(" ; ", line) if value else line for line in lines]
    if any(offices.shows_person(t) or offices.has_unknown_word(t) for t in rest):
        return "person_in_quote"
    held = value and whole(value).search(one_line(quote))
    return None if held else "quote_without_value"


def _find_value(field: str, value: str, page: Page, offices: Offices) -> str | None:
    """An office's detail as this page writes it, or None."""
    if not offices.has_form(field, value):
        return None
    if field == "mailing_address":
        value = find_quote(value, page.text) or ""
    on_page = value and whole(value).search(one_line(page.text))
    return one_line(value) if on_page else None


def _contacts_on(
    page: Page, state: dict, quotes: list[dict], offices: Offices
) -> tuple[dict[str, str], list[dict], list[str]]:
    """The contact fields this page supports, their quotes, and the quotes lost."""
    found, kept, drops = {}, [], []
    values = {
        field: _find_value(field, state[field] or "", page, offices)
        for field in CONTACTS
    }
    for item in quotes:
        text, value = find_quote(item["quote"], page.text), values[item["field"]]
        loss = contact_loss(text, value, offices) if text else "quote_not_found"
        if loss:
            drops.append(loss)
        else:
            found[item["field"]] = value
            kept.append(item | {"quote": text, "opportunity_indexes": []})
    return found, kept, drops


def _check_contacts(
    state: dict,
    quotes: list[dict],
    pages: Sequence[Page],
    offices: Offices,
    drops: list[str],
) -> tuple[dict, list[tuple[str, dict]], str | None]:
    """The contacts of the one page that supports most, their evidence, its URL."""
    # A person has to confirm a phone number first (#58).
    if (state[PHONE] or "").strip():
        drops.append(f"{PHONE}_not_confirmed")
    drops += [f"{PHONE}_quote" for item in quotes if item["field"] == PHONE]
    quotes = [item for item in quotes if item["field"] != PHONE]
    state = state | {PHONE: None}
    per_page = [_contacts_on(page, state, quotes, offices) for page in pages]
    best = max(range(len(pages)), key=lambda index: len(per_page[index][0]))
    found, kept, lost = per_page[best]
    drops += lost
    for field in CONTACTS:
        if field in found or not (state[field] or "").strip():
            continue
        if any(field in other for other, _, _ in per_page):
            drops.append(f"{field}_on_another_page")
        elif offices.has_form(field, state[field]):
            drops.append(f"{field}_not_supported")
        else:
            drops.append(f"{field}_not_office")
    url = pages[best].url
    values = dict.fromkeys(CONTACTS) | found
    return values, [(url, item) for item in kept], url if found else None


def _check_agency(
    agency: str | None, pages: Sequence[Page], offices: Offices, drops: list[str]
) -> str | None:
    if not (agency or "").strip():
        return None
    place = _locate(agency, pages)
    if place and not offices.shows_person(place[1], bare=True):
        return place[1]
    drops.append("person_in_agency" if place else "agency_not_found")
    return None


def _check_grant_names(grant: dict, offices: Offices, drops: list[str]) -> None:
    """Blank a title or agency that shows a person."""
    for field, bare in (("title", False), ("administering_agency", True)):
        if grant[field] and offices.shows_person(grant[field], bare):
            grant[field] = None
            drops.append(f"person_in_{field}")


# The contact field with the same rules as each application method. "online" has its
# own: a portal may be on any host.
_LIKE = {"email": "contact_email", "mail": "mailing_address"}


def fits_method(method: str | None, value: str, offices: Offices) -> bool:
    """Does the contact have the form its application method asks for?"""
    if method in _LIKE:
        return offices.has_form(_LIKE[method], value)
    return method == "online" and is_web_address(value)


def _find_application_contact(grant: dict, page: Page, offices: Offices) -> str | None:
    """The grant's contact as this page writes it, when it fits the method."""
    value, method = grant[CONTACT], grant["application_method"]
    if method in _LIKE:
        return _find_value(_LIKE[method], value, page, offices)
    is_portal = fits_method(method, value, offices)
    return value if is_portal and whole(value).search(one_line(page.text)) else None


def _check_application_contacts(
    grants: list[dict],
    evidence: list[tuple[str, dict]],
    pages: Sequence[Page],
    offices: Offices,
    drops: list[str],
) -> list[tuple[str, dict]]:
    """Blank each contact that does not fit its method or that no linked quote states.
    Returns the evidence without the contact quotes that support none."""
    by_url = {page.url: page for page in pages}
    found: dict[int, str] = {}
    kept = []
    for url, item in evidence:
        if item["field"] != CONTACT:
            kept.append((url, item))
            continue
        links = []
        for index in item["opportunity_indexes"]:
            value = grants[index][CONTACT] and _find_application_contact(
                grants[index], by_url[url], offices
            )
            if loss := contact_loss(item["quote"], value, offices):
                drops.append(loss)
            else:
                found[index] = value
                links.append(index)
        if links:
            kept.append((url, item | {"opportunity_indexes": links}))
        elif not item["opportunity_indexes"]:
            drops.append("quote_without_value")
    for index, grant in enumerate(grants):
        if grant[CONTACT] is not None and index not in found:
            drops.append(f"{CONTACT}_not_supported")
        grant[CONTACT] = found.get(index)
    return kept


# The whole answer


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
    offices = Offices([page.url for page in pages], [page.text for page in pages])
    grants = [dict(grant) for grant in answer["opportunities"]]
    count = len(grants)
    rules, _ = _check_items(
        answer["requirements"], "evidence_quote", pages, count, offices, drops
    )
    of_grants = [e for e in answer["evidence"] if e["field"] not in CONTACTS]
    of_state = [e for e in answer["evidence"] if e["field"] in CONTACTS]
    evidence, missing = _check_items(of_grants, "quote", pages, count, offices, drops)
    quotes = [item for _, item in evidence]
    _check_fields(grants, quotes, missing, drops)
    for index, grant in enumerate(grants):
        _check_amounts(index, grant, quotes, drops)
        _check_grant_names(grant, offices, drops)
    evidence = _check_application_contacts(grants, evidence, pages, offices, drops)

    linked = {i for _, item in rules + evidence for i in item["opportunity_indexes"]}
    kept = _kept_grants(grants, linked, drops)
    rules, evidence = _relink(rules, kept, drops), _relink(evidence, kept, drops)
    contacts, contact_quotes, contact_url = _check_contacts(
        answer["state"], of_state, pages, offices, drops
    )
    agency = _check_agency(answer["state"]["agency"], pages, offices, drops)
    extraction = {
        "opportunities": [grants[index] for index in kept],
        "requirements": [item for _, item in rules],
        "state": {"agency": agency, **contacts},
        "evidence": [item for _, item in evidence + contact_quotes],
        "federal_caps": [],
    }
    urls = {
        "opportunities": [
            _grant_url(index, evidence + rules, pages[0].url) for index in kept.values()
        ],
        "requirements": [url for url, _ in rules],
        "evidence": [url for url, _ in evidence + contact_quotes],
    }
    if contact_url:
        urls["state"] = contact_url
    return Checked(extraction, urls, drops, bool(grants) and not kept)
