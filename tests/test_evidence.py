"""Quote check. Invented pages, and the expected answers of the saved test states."""

import copy
import json
import re
from collections import Counter
from decimal import Decimal
from itertools import combinations, product, takewhile
from pathlib import Path
from random import Random

import pytest
from test_build import opportunity, quote, rule

from cmprp.evidence import Page, amounts, check_answer, find_quote
from cmprp.extract import _saved_pages

STATES = Path(__file__).parent / "fixtures" / "states"
MAIN, FORM = "https://example.org/main", "https://example.org/form"
PAGES = [
    Page(
        MAIN,
        "Example Grant\nExample Agency runs it. Awards of up to $50,000 per project.\n"
        "Second Grant\nAwards from $1,000 to $5,000. Nursing homes may apply.\n"
        "Applications are due by April 1, 2027.",
    ),
    Page(FORM, "A budget is required. Letters of support are required. Second Grant"),
]
UP_TO = "up to $50,000 per project"


def answer(opps=(), rules=(), quotes=(), caps=(), **contacts):
    contacts = dict.fromkeys(
        ("contact_email", "contact_phone", "mailing_address", "contact_page_url")
    ) | {"agency": "Example Agency", **contacts}
    return {
        "opportunities": list(opps),
        "requirements": list(rules),
        "state": contacts,
        "evidence": list(quotes),
        "federal_caps": list(caps),
    }


def grant(title="Example Grant", **over):
    """A grant without amounts or contact, unless given."""
    empty = dict.fromkeys(("funding_min", "funding_max", "application_contact"))
    return opportunity(title, **empty | over)


def title(text="Example Grant", *grants):
    return quote("title", text, grants or (0,))


# Finding a quote


@pytest.mark.parametrize(
    ("wanted", "page", "found"),
    [
        ("up to $5,000", "Awards  up\n to\u00a0$5,000.", "up to $5,000"),
        ("cafe\u0301 fund", "The caf\u00e9 fund", "caf\u00e9 fund"),
        ("caf\u00e9 fund", "The cafe\u0301 fund", "cafe\u0301 fund"),
        ("official office", "The o\ufb03cial o\ufb03ce", "o\ufb03cial o\ufb03ce"),
        ("nursing home", "a nurs\u00ading home", "nurs\u00ading home"),
        ("nursing home", "a nursing\u200b home", "nursing\u200b home"),
        ("application form", "the appli-\ncation form", "appli- cation form"),
        ("appli- cation form", "the appli-\n  cation form", "appli- cation form"),
        ("long-term care", "in long-\nterm care", "long- term care"),
        ("long-term care", "in long\u2011term care", "long\u2011term care"),
        ('the state\'s "plan"', "the state’s “plan”", "the state’s “plan”"),
        ("March 1 - April 30", "March 1 – April 30", "March 1 – April 30"),
    ],
)
def test_finds_the_same_words_and_returns_the_pages_own(wanted, page, found):
    assert find_quote(wanted, page) == found


@pytest.mark.parametrize(
    ("wanted", "page"),
    [
        ("up to $6,000", "up to $5,000"),
        ("Up to $5,000", "up to $5,000"),  # no fuzzy matching, not even case
        ("up to $5", "up to $5,000"),
        ("up to $5,", "up to $5,000"),
        ("up to $5", "up to $5 million"),
        ("up to $1", "up to $1.50"),
        ("up to 5", "up to 5%"),
        ("000 per home", "$5,000 per home"),
        ("due April 1", "due April 15"),
        ("may apply", "may apply-\ning"),
        ("may app", "may apply"),
        ("cation form", "appli-\ncation form"),
        ("longterm care", "long-term care"),
        ("two words", "two other words"),
        ("...", "wait ... here"),
        (" \u200b", "any page"),
    ],
)
def test_does_not_find_other_words(wanted, page):
    assert find_quote(wanted, page) is None


# Amounts: every case found in review. Blank is right whenever the text is unusual.


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("from $1,000 to $5,000.50", {1000, Decimal("5000.50")}),
        ("from $1,000-$5,000", {1000, 5000}),
        ("up to $1.5 million", {1_500_000}),
        ("$1.125 million", {1_125_000}),
        ("$1.1255 mil-\nlion or 0.0625 million", {1_125_500, 62_500}),
        ("$5.125 thou-\nsand", {5125}),
        ("$25000, US$300, USD 20 or USD7,000", {25000, 300, 20, 7000}),
        ("5,000 dollars", {5000}),
        ("$5,000. 25 homes", {5000, 25}),
        ("($5,000.00) 2026", {5000, 2026}),
        ("$5,000, 10,000 homes", {5000, 10_000}),
        ("$5,000. The next 100 homes", {5000, 100}),
        ("$5, 25 homes", set()),  # no comma groups yet
        ("$5,000. 100 homes", set()),
        ("$5,000 100 homes", set()),
        ("$1,000, 250", set()),
        ("$5,000/2 years", set()),
        ("$5,000.00/2 years", set()),
        ("$5,000 7/1", set()),
        ("$5,000 (2026)", set()),
        ("$5,000 M-F", set()),
        ("$5000 M-F", set()),
        ("$5,000.00 M-F", set()),
        ("$5.000 M-F", set()),
        ("$1000 K", set()),
        ("$500 K or $1.25 M", set()),
        ("$50K or $5 K¹", set()),
        ("$5,000¹", set()),
        ("$100 1/2 million", set()),
        ("$5,000 million-dollar plan", {5_000_000_000}),  # as written
        ("$5 millions", set()),
        ("$1 million 500 thousand", set()),
        ("$5.000 or 1.125", set()),
        ("$5,000.125", set()),
        ("$5.5", set()),
        ("$.50 or $ .50 or .5 million", set()),
        ("5,00,000 or 0,500 or 000", set()),
        ("50% of costs or 50 %", set()),
        ("5th or FY2026", set()),
        ("$5,000 by September 2, 2026 4. State", {5000, 4}),
        ("$5 bil-\nlion, $5 bil or $5 grand", set()),
        ("50 percent, 50 per cent, 50 per-cent or 50 per-\ncent", set()),
        ("$1 to $5 million", {5_000_000}),
        ("$1 t-\no $5 mil-\nlion", {5_000_000}),
        ("US$1 - US$5 million", {5_000_000}),
        ("$1.50 and USD 5 thousand", {5000}),
        ("$1 or $2, or $5 million", {5_000_000}),
        ("$1 to $5K, $1–$5 M or 500 to $1 billion", set()),
        ("$0 to $5 million", {5_000_000}),
        ("$500,000 to $1 million", {500_000, 1_000_000}),
        ("$1,000 to $5 million", {1000, 5_000_000}),
        ("$1 thousand to $5 million", {1000, 5_000_000}),
        ("$1 for each $5 million", {1, 5_000_000}),
        ("from $1-", set()),  # perhaps cut from "$1-$5 million"
        ("$500 to $5,000", {500, 5000}),
    ],
)
def test_amounts(text, expected):
    assert amounts(text) == expected


SPACES = (" ", "\u00a0", "\u2009", "\u202f", "\n", " \u200b")
FULL = {
    5000: ["5,000", "5,\u200b000", "5000", "5 thousand", "5 thou-\nsand", "5,000.00"],
    5_000_000: ["5 million", "5 mil-\nlion", "5 mil- lion", "5\u00a0million"]
    + ["5 mil\u00ad\nlion", "5-million", "5,000,000"],
}
UNREAD = [f"5{space}000" for space in SPACES]
UNREAD += [f"5{space}000{space}000" for space in SPACES]
UNREAD += ["5, 000", "5 ,000", "5'000", "5’000", "5.000", "5- 000", "5,000, 250"]
UNREAD += ["5 hundred", "5 billion", "5 bil-\nlion", "5 trillion", "5 mil", "5 mm"]
UNREAD += ["5K", "5.0K", "5 K", "5M", "5 M", "5bn", "5-\nmillion", "5 hundred thousand"]
UNREAD += ["5 1/2 million", "100 1/2 million", "5½", "5 ½ million", "5 1/2", "5⁄2"]
UNREAD += ["5 bil", "5 grand", "5 percent", "5 per cent", "5 per-\ncent", "5percent"]
UNREAD += ["5%", "5 %", "5,000/2", "5,000.125", "5,000 100", "1000 K"]


@pytest.mark.parametrize(
    ("written", "value"),
    [(form, value) for value, forms in FULL.items() for form in forms]
    + [(form, None) for form in UNREAD],
)
@pytest.mark.parametrize("sign", ["$", "", "USD ", "USD"])
def test_no_cut_of_a_page_gives_another_amount(sign, written, value):
    text = f"Awards of up to {sign}{written} per home."
    read = set()
    for start, end in combinations(range(len(text) + 1), 2):
        if found := find_quote(text[start:end], text):
            read |= amounts(found) | amounts(text[start:end])
    assert read == (set() if value is None else {value})


@pytest.mark.parametrize("join", [" to ", " and ", ", or ", "-", " – ", " t-\no "])
@pytest.mark.parametrize("small", ["$1", "1", "USD 1", "$500", "$1.50", "$0"])
def test_no_cut_reads_a_small_number_joined_to_millions(small, join):
    text = f"Awards of {small}{join}$5 million per home."
    read = set()
    for start, end in combinations(range(len(text) + 1), 2):
        if found := find_quote(text[start:end], text):
            read |= amounts(found) | amounts(text[start:end])
    assert read == {5_000_000}


DATES = ["September 2, 2026", "Sept. 2, 2026", "SEP 2 2026", "Sep-\ntember 2nd, 2026"]
DATES += [f"{month} 12,2026" for month in ("Jan", "Feb.", "Mar", "Apr.", "May", "Jun")]
DATES += [
    f"{month} 31, 1999" for month in ("Jul", "Aug.", "Oct", "Nov.", "Dec", "June")
]


@pytest.mark.parametrize("date", DATES)
def test_full_date_is_found_only_whole(date):
    text = f"5. Due {date} 4. State Response"
    first, last = text.index(date), text.index(date) + len(date)
    for start, end in combinations(range(len(text) + 1), 2):
        wanted = text[start:end]
        if find_quote(wanted, text):
            start += len(wanted) - len(wanted.lstrip())
            end -= len(wanted) - len(wanted.rstrip())
            assert not first < start < last
            assert not first < end < last
    assert find_quote(text[first:last], text)
    assert find_quote("4. State Response", text)
    assert find_quote(text[:last], text)


@pytest.mark.parametrize(
    "text",
    [
        *("we may 1, 2026 4.", "Maya 1, 2026 4.", "May 32, 2026 4.", "May 1, 5000 4."),
        *("$May 1, 2026 4.", "May 1, 2026,500 4.", "May 1, 2026/27 4."),
        *("May 1, 20265 4.", "May 1, 2026% 4."),
    ],
)
def test_other_text_is_not_a_date(text):
    assert find_quote("4.", text) is None


def test_cut_amount_is_looked_for_further_on():
    text = "up to $5 000, up to $5 million, up to $5 for each"
    assert find_quote("up to $5", text) == "up to $5"
    assert find_quote("up to $5", text[:-14]) is None
    assert find_quote("April 1", "April 1, 2027") is None
    assert find_quote("5,000", "$5,000") is None


MONTHS = ("April", "Sept", "January", "March", "May", "June", "July", "August")
MONTHS += ("September", "October", "November", "December", "February")
JOINS = ("to", "and", "or")


def slow_clusters(text: str) -> list[tuple[int, int]]:
    """The cluster rule once more, one character at a time and without patterns."""
    scales = {"hundred", "thousand", "million", "billion", "trillion"}
    scales |= {"k", "m", "mm", "mil", "bn", "bil", "grand"}
    scales |= {word + "s" for word in scales}
    percents = {"percent", "per cent"}
    signs, fractions = "$£€¥", "¼½¾⅓⅔"

    def is_letter(char: str) -> bool:
        return char.isascii() and char.isalpha()

    def word_end(i: int) -> int:
        while i < len(text) and (text[i].isalnum() or text[i] == "_"):
            i += 1
        return i

    def sentence_ends(i: int) -> bool:
        before, after = text[:i], text[i:].lstrip(".,)]")
        if before[-3:-2] == "." and before[-2:].isdigit():
            before = before[:-3]
        groups = before[-4:-3] == "," and before[-3:].isdigit()
        number = after[1:4]
        three = number.isdigit() and len(number) == 3 and not after[4:5].isdigit()
        starts = after[:1] == " " and after[1:2].isdigit()
        return groups and after != text[i:] and starts and not three

    def date_end(i: int) -> int:
        """Where a full date that starts here ends, or 0."""
        before = text[:i].removesuffix(" ")[-1:]
        if text[i - 1 : i].isalnum() or (before and before in signs):
            return 0
        for month in (month for month in MONTHS if text.startswith(month, i)):
            for gap, day in product((" ", ". ", "."), range(1, 32)):
                for comma, year in product(
                    (", ", ",", " "), map(str, range(2024, 2029))
                ):
                    date = f"{month}{gap}{day}{comma}{year}"
                    if text.startswith(date, i):
                        after = text[i + len(date) :]
                        glued = after[:1].isalnum() or after[:1] in tuple(signs + "%")
                        glued |= after[:1] not in ("", " ") and after[1:2].isdigit()
                        return 0 if glued else i + len(date)
        return 0

    found, i = [], 0
    while i < len(text):
        if text[i] in "AFJMSOND" and date_end(i):
            found.append((i, date_end(i)))
            i = date_end(i)
            continue
        if not text[i].isdigit() or not text[i].isdecimal():
            i += 1
            continue
        start = i
        while start and (text[start - 1].isalnum() or text[start - 1] == "_"):
            start -= 1
        glued = text[start:i]
        if start == i or glued.lower() == "usd":
            before = start
            if not glued and before and text[before - 1] in ".,":
                before -= 1
            head = text[: before - (text[before - 1 : before] == " ")]
            if not glued and head[-1:] and head[-1] in signs:
                start = len(head) - 1
            elif not glued and head[-3:].lower() == "usd" and not head[-4:-3].isalnum():
                start = len(head) - 3
            else:
                start = before
        if found:
            start = max(start, found[-1][1])
        end = word_end(i)
        while not sentence_ends(end):
            k = end
            while (
                k < len(text) and not text[k].isalnum() and text[k] not in signs + "%"
            ):
                k += 1
            words = text[k:].lower()
            percent = next((p for p in percents if words.startswith(p)), "")
            if text[k : k + 1] == "%":
                end = k + 1
            elif percent and not words[len(percent) :][:1].isalpha():
                end = word_end(k + len(percent))
            elif (
                text[k : k + 1].isdecimal()
                or text[k : k + 1] in tuple(fractions)
                or "".join(takewhile(is_letter, text[k:])).lower() in scales
            ):
                end = word_end(k)
            else:
                break
        found.append((start, end))
        i = end

    def has_scale(cluster: str) -> bool:
        letters = "".join(char if is_letter(char) else " " for char in cluster)
        return any(word in scales for word in letters.lower().split())

    def is_small(cluster: str) -> bool:
        number = cluster.lower().removeprefix("usd").lstrip(signs + " ")
        whole, _, cents = number.partition(".")
        return whole.isdigit() and len(whole) < 4 and (cents or "0").isdigit()

    after, scaled = len(text), True  # more may have been cut off here
    for k in range(len(found) - 1, -1, -1):
        start, end = found[k]
        join = text[end:after].lower().strip().removesuffix("us").strip()
        joined = join.removeprefix(",").strip() in JOINS or (
            join and not join.strip("-")
        )
        if scaled and joined and is_small(text[start:end]):
            found[k] = (start, after)
        else:
            scaled = has_scale(text[start:end])
        after = start
    return found


def slow_find(quote: str, text: str) -> bool:
    """Is the quote on the page as whole words, outside every cluster it would cut?"""
    clusters, at = slow_clusters(text), text.find(quote)
    while at >= 0:
        end = at + len(quote)
        whole = not (text[:at][-1:].isalnum() and quote[0].isalnum())
        whole &= not (quote[-1].isalnum() and text[end : end + 1].isalnum())
        if whole and not any(a < edge < b for a, b in clusters for edge in (at, end)):
            return True
        at = text.find(quote, at + 1)
    return False


PARTS = ["$", "€", "USD ", "USD", "5", "50", "100", "250", "1,000", "2026", "000", "½"]
PARTS += [" ", " ", " ", ",", ", ", ". ", ".", "/", "-", ") ", " (", "'", "%", ".50"]
PARTS += ["million", "thousand", "K", "M", "hundred", "homes", "to", "millions", "x"]
PARTS += [" to ", " or ", "-", "percent", "per cent", "grand", "bil", " $1", "April 1"]
PARTS += ["April 1, 2026", "Sept. 2 2026", "$1 to $5 million", "$2 - 5 million"]


def test_cuts_agree_with_a_slow_check_on_random_text():
    random = Random(10)
    found = 0
    for _ in range(1500):
        text = " ".join("".join(random.choices(PARTS, k=12)).split())
        if re.search(r"[^\W\d_]- [^\W\d_]", text):
            continue  # a split word, which the slow check does not know
        for _ in range(12):
            start, end = sorted(random.sample(range(len(text) + 1), 2))
            wanted = text[start:end].strip()
            if any(char.isalnum() for char in wanted):
                expected = slow_find(wanted, text)
                assert bool(find_quote(wanted, text)) == expected, (wanted, text)
                found += expected
    assert found > 1000


JOINED, HYPHENATED = "the application form", "the appli-cation form"
SPLITS = [
    f"the appli{hyphen}{space}cation form"
    for hyphen in ("-", "\u2010", "\u00ad")
    for space in (" ", "\n", "\u00a0", " \n ", "\u200b\n")
]


@pytest.mark.parametrize("split", SPLITS)
@pytest.mark.parametrize("other", [JOINED, HYPHENATED, "the appli- cation form"])
def test_split_word_matches_both_ways(split, other):
    assert find_quote(split, other) == other
    assert find_quote(other, split) == " ".join(split.split())
    assert find_quote("cation form", split) is None
    assert find_quote("the appli", split) is None


def test_hyphen_used_as_a_dash_does_not_hide_a_sentence():
    text = "movement and function- This may include"
    assert find_quote("This may include", text) == "This may include"
    assert find_quote("movement and function", text) == "movement and function"


def test_joined_and_hyphenated_words_stay_different():
    assert find_quote(JOINED, HYPHENATED) is None
    assert find_quote(HYPHENATED, JOINED) is None
    text = "all pre- and post-award costs"
    assert find_quote(text, text) == text


# The saved test states


def expected_answer(state: str) -> dict:
    return json.loads((STATES / state / "expected.json").read_text("utf-8"))["expected"]


ALL_STATES = sorted(folder.name for folder in STATES.iterdir() if folder.is_dir())


def expected_quotes(state: str) -> list[str]:
    known = expected_answer(state)
    quotes = [item["quote"] for item in known["evidence"]]
    quotes += [item["evidence_quote"] for item in known["requirements"]]
    return quotes


def test_phone_and_postcode_side_by_side_are_both_found():
    """The two IL quotes that were refused before: "62761 (217) 782-5180"."""
    texts = [page.text for page in _saved_pages(STATES / "IL")]
    address = "525 West Jefferson Street Springfield, Illinois 62761"
    for wanted in ("(217) 782-5180", address):
        assert wanted in expected_quotes("IL")
        assert any(find_quote(wanted, text) for text in texts)


@pytest.mark.parametrize(
    ("wanted", "found"),
    [
        ("(217) 555-0100", True),
        ("5 Elm Street Exampleville, IL 62761", True),
        ("5 Elm Street Exampleville, IL 62761 (217) 555-0100", True),
        ("62761 (217) 555-0100", False),  # would look like a sum
        ("5 Elm Street Exampleville, IL 6276", False),
        ("(217) 555", False),
        ("555-0100", False),
        ("62761 (217)", False),
    ],
)
def test_phone_and_postcode_end_where_their_format_ends(wanted, found):
    text = "5 Elm Street\nExampleville, IL 62761\n(217) 555-0100\nFax"
    assert bool(find_quote(wanted, text)) == found


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("$62761 (217) 555-0100", set()),  # a sum: not a postcode
        ("up to $5,000 (217) 555-0100", set()),  # still unclear, as before
        ("$ 217-555-0100", set()),
        ("50000 000 (217) 555-0100", set()),
        ("50000 million", {50_000_000_000}),
        ("Exampleville, IL 62761", set()),
        ("Exampleville, Illinois 62761-1234", set()),
        ("62761 (217) 555-0100", set()),
        ("2175550100", set()),
        ("217-555-0100", set()),
    ],
)
def test_phone_numbers_add_no_amounts(text, expected):
    assert amounts(text) == expected


@pytest.mark.parametrize(
    "phone", ["217 555 0100", "(217) 555-0100", "217-555-0100", "1-217-555-0100"]
)
@pytest.mark.parametrize(
    "between",
    [
        *(" #", " # ", "#", " / ", ", ", " (", " - ", " ", "\n", ". ", " ext. #"),
        *(" Ext. No. ", " extn. ", " extn ", " Extension Number: ", ", exten-\nsion "),
        *(" EXT NO ", " (ext. no. ", "x", " x. ", " press ", ", then dial ", " or "),
        *(" option ", ", mailbox ", " ext:", " Ext. #"),
    ],
)
@pytest.mark.parametrize("number", ["1234", "1,234", "12345"])
def test_number_after_a_phone_is_no_amount(phone, between, number):
    text = f"Phone: {phone}{between}{number}"
    assert amounts(text) == set()
    for end in ("", ")", " for help", ". Awards are up to $5,000."):
        assert find_quote(number, text + end) is None


@pytest.mark.parametrize("phone", ["217 555 0100", "(217) 555-0100"])
def test_sum_street_and_second_phone_after_a_phone_are_kept(phone):
    assert find_quote("$5,000", f"{phone} $5,000 a year") == "$5,000"
    assert find_quote("5 Elm Street", f"{phone}\n5 Elm Street") == "5 Elm Street"
    assert find_quote("(217) 555-0101", f"{phone} (217) 555-0101") == "(217) 555-0101"


@pytest.mark.parametrize("state", ALL_STATES)
def test_every_expected_quote_is_found_and_a_changed_one_is_not(state):
    texts = [page.text for page in _saved_pages(STATES / state)]
    for wanted in expected_quotes(state):
        assert any(find_quote(wanted, text) for text in texts)
        word = max(re.findall(r"[A-Za-z]+", wanted) or [""], key=len)
        changed = {wanted.replace(word, "xylophone", 1)} if word else set()
        for digit in re.findall(r"\d", wanted)[:1]:
            changed.add(wanted.replace(digit, str((int(digit) + 5) % 10), 1))
        assert changed
        for other in changed:
            assert not any(find_quote(other, text) for text in texts)


def respaced(text: str, step: int) -> str:
    """The text with line-end hyphens, hidden characters and other spaces."""
    count = 0

    def split(match: re.Match) -> str:
        nonlocal count
        count += 1
        if count % step:
            return match[0]
        return match[0] + ("-\n", "- ", "\u00ad", "\u00ad\n", "\u200b")[count % 5]

    text = re.sub(r"[A-Za-z](?=[A-Za-z])", split, text)
    return re.sub(r" (?=\w)", lambda m: "\u00a0" if m.start() % 3 else " \n", text)


@pytest.mark.parametrize("state", ALL_STATES)
@pytest.mark.parametrize("step", [3, 7])
def test_expected_quotes_survive_a_badly_broken_page(state, step):
    texts = [page.text for page in _saved_pages(STATES / state)]
    broken = [respaced(text, step) for text in texts]
    for wanted in expected_quotes(state):
        assert any(find_quote(wanted, text) for text in broken)
        assert any(find_quote(respaced(wanted, step), text) for text in texts)


@pytest.mark.parametrize("state", ALL_STATES)
def test_expected_quotes_with_any_digit_changed_are_not_found(state):
    texts = [page.text for page in _saved_pages(STATES / state)]
    for wanted in set(expected_quotes(state)):
        for match in re.finditer(r"\d", wanted):
            digit = str((int(match[0]) + 5) % 10)
            changed = wanted[: match.start()] + digit + wanted[match.end() :]
            assert not any(find_quote(changed, text) for text in texts)


# Expected rules that are lost as if they named a person: a word like "contact" or
# "director" and a capitalized word that is not in the list. No contact is lost.
LOST_RULES = {
    "IL": ["When applicants attempt to"],
    "TN": ["Each letter of support must include", "Taking exception to state"],
    "WV": ["Following notification that", "The application shall include"],
}
# Blank until a person confirms them (#58). No other contact is lost.
PHONES = ("AZ", "IL", "IN", "WV")


def without_lost_rules(state: str) -> dict:
    known = expected_answer(state)
    starts = tuple(LOST_RULES.get(state, ()))  # none: nothing starts with ()
    left = [
        item
        for item in known["requirements"]
        if not any(
            item[key].startswith(starts) for key in ("requirement", "evidence_quote")
        )
    ]
    assert len(known["requirements"]) - len(left) == len(starts)
    assert bool(known["state"]["contact_phone"]) == (state in PHONES)
    return known | {
        "requirements": left,
        "state": known["state"] | {"contact_phone": None},
        "evidence": [e for e in known["evidence"] if e["field"] != "contact_phone"],
    }


@pytest.mark.parametrize("state", ALL_STATES)
def test_expected_answers_lose_only_the_listed_rules(state):
    given = expected_answer(state)
    checked = check_answer(given, _saved_pages(STATES / state))
    phone = ["contact_phone_not_confirmed", "contact_phone_quote"]
    phone = phone if state in PHONES else []
    lost = [drop for drop in checked.drops if drop not in phone]
    assert len(lost) == len(LOST_RULES.get(state, ()))
    assert len(checked.drops) == len(lost) + len(phone)
    known = without_lost_rules(state)

    def in_order(answer: dict) -> dict:
        quotes = sorted(answer["evidence"], key=lambda e: (e["field"], e["quote"]))
        return answer | {"evidence": quotes}

    assert in_order(checked.extraction) == in_order(known)


# Each row of the table


def test_rule_and_evidence_without_a_found_quote_are_dropped():
    given = answer(
        [grant()],
        [rule(quote="A budget is required."), rule("Made up.", quote="A cat is due.")],
        [title(), quote("open_date", "opens on May 1", [0])],
    )
    before = copy.deepcopy(given)
    checked = check_answer(given, PAGES)
    assert [r["requirement"] for r in checked.extraction["requirements"]] == [
        "Include a budget."
    ]
    assert [e["field"] for e in checked.extraction["evidence"]] == ["title"]
    assert checked.drops == ["evidence_quote_not_found", "quote_not_found"]
    assert given == before


@pytest.mark.parametrize(
    ("quotes", "expected"),
    [
        ([quote("funding_max", UP_TO, [0])], 50000),
        ([], None),  # no quote
        ([quote("funding_max", "up to $50,000 a year", [0])], None),  # not found
        ([quote("funding_max", "up to $50", [0])], None),  # a cut-off number
        ([quote("funding_max", "to $5,000", [0])], None),  # another amount
        ([quote("funding_basis", UP_TO, [0])], None),  # another field
        ([quote("funding_max", UP_TO, [1])], None),  # another grant
        ([quote("funding_max", UP_TO, [])], None),  # no grant named
    ],
)
def test_amount_needs_its_own_quote(quotes, expected):
    given = answer(
        [grant(funding_max=50000), grant("Second Grant")],
        quotes=[title(), title("Second Grant", 1), *quotes],
    )
    checked = check_answer(given, PAGES)
    assert checked.extraction["opportunities"][0]["funding_max"] == expected
    assert ("funding_max_not_supported" in checked.drops) == (expected is None)


@pytest.mark.parametrize(
    ("text", "value", "expected"),
    [
        ("from $1 through $5 million", 1, None),
        ("5 to 10 percent of costs", 5, None),
        ("up to $99", 99, None),
        ("up to $100", 100, 100),
    ],
)
def test_no_grant_pays_less_than_100_dollars(text, value, expected):
    page = Page("https://example.gov/grant", f"Example Grant pays {text}.")
    quotes = [quote("title", "Example Grant", [0]), quote("funding_max", text, [0])]
    checked = check_answer(answer([grant(funding_max=value)], quotes=quotes), [page])
    assert checked.extraction["opportunities"][0]["funding_max"] == expected


@pytest.mark.parametrize(("cap", "expected"), [(50000, 0), (60000, None), (None, None)])
def test_zero_minimum_rests_on_a_supported_cap(cap, expected):
    quotes = [quote("funding_max", UP_TO, [0]), quote("funding_min", UP_TO, [0])]
    given = answer([grant(funding_min=0, funding_max=cap)], quotes=[title(), *quotes])
    found = check_answer(given, PAGES).extraction["opportunities"][0]
    assert found["funding_min"] == expected


@pytest.mark.parametrize(
    ("text", "cap", "expected"),
    [
        ("up to $5,000 per home", 5000, 0),
        ("$0 to $5,000", 5000, 0),
        ("up to 2 awards of $5,000 in 2026", 5000, 0),  # not money
        ("a maximum of $5,000, or $15,000 for groups", 5000, 0),  # above the cap
        ("up to $1.5 mil-\nlion", 1_500_000, 0),
        ("from $1,000 to $5,000", 5000, None),
        ("from 1,000 to $5,000", 5000, None),
        ("from USD 1,000, at most USD 5,000", 5000, None),
        ("from 1,000 dollars to $5,000", 5000, None),
        ("from 1 thou-\nsand to $5,000", 5000, None),
        ("from $1 000 to $5,000", 5000, None),  # cannot be read
        ("from $2 hundred to $5,000", 5000, None),
        ("from $1.125 to $5,000", 5000, None),
        ("from 1,000 to 5,000 dollars", 5000, None),
        ("from 1,000, at most $5,000", 5000, None),
        ("from USD1,000 to $5,000", 5000, None),
        ("from $1K to $5,000", 5000, None),
        ("from $50 to $5,000", 5000, None),
        ("from 500 to $5,000", 5000, None),
        ("up to 50% of $5,000", 5000, None),  # an unread cluster
        ("by April 1, 2026 up to $5,000", 5000, 0),
        ("Sept. 2nd, 2026 - Dec-\nember 1 2026: up to $5,000", 5000, 0),
        ("by April 1, $2026 up to $5,000", 5000, None),
        ("by $April 1, 2026 up to $5,000", 5000, None),
        ("by April 1, 2026 from $1,000 to $5,000", 5000, None),
        ("up to 50 percent of $5,000", 5000, None),
        ("up to 50 per cent of $5,000", 5000, None),
        ("from $5 grand to $5,000,000", 5_000_000, None),
        ("from 1 to $5 million", 5_000_000, None),
        ("from $1-$5 million", 5_000_000, None),
        ("from 1,000 dol-\nlars to $5,000", 5000, None),
        ("from 2000 dollars to $5,000", 5000, None),  # no year
        ("from 2000 dol-\nlars to $5,000", 5000, None),
        ("from 1999 USD to $5,000", 5000, None),
        ("from 50 dollars to $5,000", 5000, None),
        ("from 50 U.S. dollars to $5,000", 5000, None),
        ("from 50 US dollars to $5,000", 5000, None),
        ("from 2000 American dollars to $5,000", 5000, None),
        ("from 50 to $5,000", 5000, None),
        ("from 2000 to $5,000", 5000, None),
        ("from 50 per home to $5,000", 5000, None),
        ("in 2000 dollars, at most $5,000", 5000, None),
        ("up to 2 awards of 5,000 dollars each", 5000, 0),
        ("1 award of 5,000 U.S. dollars", 5000, 0),
        ("from 50 award dollars to $5,000", 5000, None),
        ("a 3-year project in 2026, up to 5,000 dollars", 5000, 0),
        ("by April 1, 2026 up to 5,000 dollars", 5000, 0),
        ("up to 5,000 dollars for 25 nursing homes in June 2026", 5000, 0),
        ("from U-\nSD 1,000, at most $5,000", 5000, None),
        ("from 1,000 U- SD, at most $5,000", 5000, None),
        ("from 1,000 t-\no $5,000", 5000, None),
        ("from 1,000 a-\nnd $5,000", 5000, None),
        ("from 1 mil-\nlion to $5,000,000", 5_000_000, None),
    ],
)
@pytest.mark.parametrize("field", ["funding_min", "funding_max"])
def test_zero_minimum_needs_quotes_without_a_smaller_sum(text, cap, expected, field):
    texts = {"funding_min": "the cap applies", "funding_max": "the cap applies"}
    texts = dict.fromkeys(texts, f"up to ${cap:,} each") | {field: text}
    quotes = [quote(name, words, [0]) for name, words in texts.items()]
    given = answer([grant(funding_min=0, funding_max=cap)], quotes=[title(), *quotes])
    pages = [*PAGES, Page(FORM, "\n".join(texts.values()))]
    found = check_answer(given, pages).extraction["opportunities"][0]
    assert (found["funding_min"], found["funding_max"]) == (expected, cap)


@pytest.mark.parametrize(
    ("low", "high", "cap", "expected"),
    [
        ("Minimum award $0", "Maximum award $5,000", 5000, 0),
        ("Minimum award $0", "From $1,000 to $5,000", 5000, None),
        ("Minimum award 0", "Maximum award $5,000", 5000, 0),
        ("$0 to $5,000", "$0 to $5,000", 5000, 0),
        ("$0 to $6,000 by topic", None, None, None),
        ("$0 for up to 2 homes in 2026", None, None, 0),
        ("Minimum award $0", None, None, 0),
        ("$0 match, minimum $1,000", "Maximum award $5,000", 5000, None),
        ("0 match, minimum 1,000 dol-\nlars", "Maximum award $5,000", 5000, None),
        ("$0 match, minimum $1 000", "Maximum award $5,000", 5000, None),
        ("0% match", "Maximum award $5,000", 5000, None),
        ("No minimum award", "Maximum award $5,000", 5000, None),
    ],
)
def test_explicit_zero_minimum(low, high, cap, expected):
    quotes = [quote("funding_min", low, [0])]
    quotes += [quote("funding_max", high, [0])] if high else []
    given = answer([grant(funding_min=0, funding_max=cap)], quotes=[title(), *quotes])
    pages = [*PAGES, Page(FORM, f"{low}\n{high}")]
    found = check_answer(given, pages).extraction["opportunities"][0]
    assert (found["funding_min"], found["funding_max"]) == (expected, cap)


@pytest.mark.parametrize(
    ("quotes", "kept"),
    [
        ([], True),  # no quote was given at all
        ([quote("intake_type", "always open", [0])], False),
        ([quote("intake_type", "always open", [])], False),
        (
            [
                quote("intake_type", "always open", [0]),
                quote("intake_type", "due by April 1, 2027", [0]),
            ],
            True,
        ),
    ],
)
def test_other_field_is_blanked_when_all_its_quotes_are_missing(quotes, kept):
    checked = check_answer(answer([grant()], quotes=[title(), *quotes]), PAGES)
    found = checked.extraction["opportunities"][0]
    assert found["intake_type"] == ("rolling" if kept else None)
    assert found["funding_basis"] == "project"
    assert ("intake_type_not_supported" in checked.drops) != kept


@pytest.mark.parametrize("links", [[1], [0, 1], [0, 0]])
def test_bad_links_drop_the_item(links):
    given = answer(
        [grant()],
        [rule(quote="A budget is required.", grants=links)],
        [title(), quote("funding_basis", UP_TO, links)],
    )
    checked = check_answer(given, PAGES)
    assert checked.extraction["requirements"] == []
    assert len(checked.extraction["evidence"]) == 1
    assert checked.drops == ["bad_grant_link"] * 2


@pytest.mark.parametrize(
    ("first", "quotes", "reason"),
    [
        (grant(" "), [title("Example Grant")], "grant_without_title"),
        (grant("Made Up"), [title("Made Up")], "grant_without_title"),
        (grant(), [], "grant_without_quote"),
        (grant("SECOND  grant"), [title("Second Grant")], "repeated_grant"),
    ],
)
def test_dropped_grant_renumbers_the_rest(first, quotes, reason):
    budget = "A budget is required."
    given = answer(
        [first, grant("Second Grant"), grant("Example grant")],
        [rule("Both.", quote=budget, grants=[0, 2]), rule("General.", quote=budget)],
        [*quotes, title("Second Grant", 1), title("Example Grant", 2)],
    )
    if reason == "grant_without_quote":
        given["requirements"].pop(0)
    if reason == "repeated_grant":  # the first of two stays
        given["opportunities"][:2] = [given["opportunities"][1], first]
    checked = check_answer(given, PAGES)
    assert reason in checked.drops
    titles = [g["title"] for g in checked.extraction["opportunities"]]
    assert titles == ["Second Grant", "Example grant"]
    links = {
        item.get("requirement", item.get("quote")): item["opportunity_indexes"]
        for item in checked.extraction["requirements"] + checked.extraction["evidence"]
    }
    assert links["Example Grant"] == [1]
    assert links["General."] == []
    if reason != "grant_without_quote":
        assert links["Both."] == ([0, 1] if reason == "repeated_grant" else [1])


def test_rule_of_a_dropped_grant_does_not_become_general():
    own = rule(quote="A budget is required.", grants=[0])
    checked = check_answer(answer([grant("")], [own]), PAGES)
    assert checked.extraction["opportunities"] == []
    assert checked.extraction["requirements"] == []
    assert checked.drops == ["grant_without_title", "item_of_dropped_grant"]


def test_grant_with_only_a_rule_of_its_own_is_kept():
    own = rule(quote="A budget is required.", grants=[0])
    checked = check_answer(answer([grant()], [own]), PAGES)
    assert len(checked.extraction["opportunities"]) == 1
    assert checked.source_urls["opportunities"] == [FORM]


def test_blank_rule_and_federal_caps_are_dropped():
    cap = {
        "category": "Example",
        "cap_per_facility_per_year": 1,
        "multi_year_max": None,
        "max_duration_months": None,
    }
    blank = rule(" ", quote="A budget is required.")
    checked = check_answer(answer(rules=[blank], caps=[cap]), PAGES)
    assert checked.extraction["requirements"] == []
    assert checked.extraction["federal_caps"] == []
    assert Counter(checked.drops) == {"blank_rule": 1, "federal_cap": 1}


# Contacts. All names, addresses and numbers are invented.

OFFICE = "https://health.example.gov/cmp"
MAILBOX, PHONE = "cmp@health.example.gov", "(217) 555-0100"
ADDRESS = "5 Elm Street, Exampleville, Ohio 43000"
CONTACT_PAGE = "https://health.example.gov/contact-us"
PORTAL = "https://forms.example.com/cmp/apply"
DETAILS = {
    "contact_email": MAILBOX,
    "mailing_address": ADDRESS,
    "contact_page_url": CONTACT_PAGE,
}


def office_page(*lines: str, url: str = OFFICE) -> Page:
    return Page(
        url,
        "\n\n".join(
            ["Example Grant", "Example Agency", *["Office of Care"] * 4, *lines]
        ),
    )


def check_contacts(details: dict, *pages: Page):
    quotes = [quote(field, value) for field, value in details.items()]
    given = answer([grant()], quotes=[title(), *quotes], **details)
    return check_answer(given, pages)


def kept_contacts(checked) -> dict:
    found = checked.extraction["state"]
    return {field: found[field] for field in DETAILS if found[field]}


def test_office_details_are_kept_with_their_quotes_and_page():
    lines = [MAILBOX, CONTACT_PAGE, ADDRESS, PHONE]
    page = office_page(*lines)
    checked = check_contacts(DETAILS, PAGES[0], page)
    assert checked.drops == []
    assert kept_contacts(checked) == DETAILS
    assert checked.source_urls["state"] == OFFICE
    assert checked.source_urls["evidence"] == [MAIN] + [OFFICE] * 3
    quotes = [quote(field, value) for field, value in DETAILS.items()]
    assert checked.extraction["evidence"][1:] == quotes


@pytest.mark.parametrize("beside", ["Maria {}", "{} (Maria)", "MARIA: {}", "Doe\n{}"])
@pytest.mark.parametrize("field", ["contact_email", "mailing_address"])
def test_single_name_beside_a_contact_is_not_kept(field, beside):
    text = beside.format(DETAILS[field])
    state = {field: DETAILS[field]}
    given = answer([grant()], quotes=[title(), quote(field, text)], **state)
    checked = check_answer(given, [office_page(text)])
    assert kept_contacts(checked) == {}
    assert "person_in_quote" in checked.drops
    assert "maria" not in str(checked).lower() and "Doe" not in str(checked)


NUMBERS = [PHONE, "217-555-0100", "217.555.0100", "217 555 0100", "2175550100"]
NUMBERS += ["1-217-555-0100", "555-0100", "217-555-\n0100", "(217) 555-0100 x12"]


@pytest.mark.parametrize("number", NUMBERS)
def test_no_phone_number_is_published(number):
    """In no field, whatever stands around it, and each loss is counted."""
    line = f"Office of Care {number}"
    page = office_page(line, "Resources", number, "A budget is required.")
    given = answer(
        [grant(line), grant(administering_agency=line)],
        [rule(line, quote="A budget is required."), rule("Budget.", quote=line)],
        [title(line, 0), title("Example Grant", 1), quote("intake_type", line, [1])]
        + [quote("contact_phone", number)],
        agency=line,
        contact_phone=number,
    )
    checked = check_answer(given, [page])
    assert "555" not in str(checked) and "0100" not in str(checked)
    assert checked.extraction["state"]["contact_phone"] is None
    assert Counter(checked.drops) == {
        "contact_phone_not_confirmed": 1,
        "contact_phone_quote": 1,
        "person_in_rule": 1,
        "person_in_evidence_quote": 1,
        "person_in_quote": 2,
        "person_in_agency": 1,
        "person_in_administering_agency": 1,
        "intake_type_not_supported": 1,
        "title_not_supported": 1,
        "grant_without_title": 1,
    }


@pytest.mark.parametrize("number", NUMBERS)
@pytest.mark.parametrize("field", DETAILS)
def test_phone_beside_a_contact_costs_only_a_quote_that_holds_it(field, number):
    value = DETAILS[field]
    for line in (f"{value} {number}", f"{number} {value}", f"{value}\n{number}"):
        page = office_page(line)
        assert kept_contacts(check_contacts({field: value}, page)) == {field: value}
        given = answer(
            [grant()], quotes=[title(), quote(field, line)], **{field: value}
        )
        checked = check_answer(given, [page])
        assert kept_contacts(checked) == {}
        assert "person_in_quote" in checked.drops
        assert "0100" not in str(checked)


def test_no_contact_means_no_contact_page():
    checked = check_contacts({}, office_page(*DETAILS.values()))
    assert (checked.drops, kept_contacts(checked)) == ([], {})
    assert "state" not in checked.source_urls


@pytest.mark.parametrize(
    ("field", "value", "line", "reason"),
    [
        ("contact_email", MAILBOX, "nothing", "supported"),
        ("contact_email", MAILBOX, f"jane.{MAILBOX}", "supported"),
        ("contact_email", MAILBOX, f"{MAILBOX}.example", "supported"),
        ("contact_email", MAILBOX, f"office-\n{MAILBOX}", "supported"),
        ("contact_email", "jane.doe@example.gov", None, "office"),
        ("contact_email", "cmp@example.com", None, "office"),
        ("mailing_address", ADDRESS, "5 Elm Street, Exampleville", "supported"),
        ("mailing_address", ADDRESS, f"{ADDRESS}-1234", "supported"),
        ("mailing_address", ADDRESS, f"Attn: Jane Doe, {ADDRESS}", None),
        ("mailing_address", f"Jane Doe, {ADDRESS}", None, "office"),
        ("mailing_address", "5 Elm Street, Exampleville", None, "office"),
        ("contact_page_url", CONTACT_PAGE, f"{CONTACT_PAGE}/jane", "supported"),
        ("contact_page_url", CONTACT_PAGE, "Contact Us", "supported"),
        ("contact_page_url", "https://example.com/contact", None, "office"),
    ],
)
def test_other_details_are_blank_with_a_reason(field, value, line, reason):
    checked = check_contacts({field: value}, office_page(line or value))
    if reason is None:  # the address alone is the office's
        assert kept_contacts(checked) == {field: value}
        return
    assert kept_contacts(checked) == {}
    assert f"{field}_not_{reason}" in checked.drops
    assert len(checked.drops) == 2  # the value and its quote
    assert [e["field"] for e in checked.extraction["evidence"]] == ["title"]


@pytest.mark.parametrize(
    "quotes",
    [
        [],
        [quote("contact_email", "Example Agency")],
        [quote("mailing_address", MAILBOX)],
        [quote("contact_email", f"Jane Doe {MAILBOX}")],
    ],
)
def test_contact_needs_a_quote_that_holds_it_and_no_person(quotes):
    given = answer([grant()], quotes=[title(), *quotes], contact_email=MAILBOX)
    checked = check_answer(given, [office_page(f"Jane Doe {MAILBOX}")])
    assert kept_contacts(checked) == {}
    assert "contact_email_not_supported" in checked.drops


def test_contacts_of_two_pages_are_never_mixed():
    first = office_page(MAILBOX, url=OFFICE)
    second = office_page(ADDRESS, CONTACT_PAGE, PHONE, url=f"{OFFICE}/2")
    checked = check_contacts(DETAILS, first, second)
    assert kept_contacts(checked) == {
        "mailing_address": ADDRESS,
        "contact_page_url": CONTACT_PAGE,
    }
    assert checked.drops == ["quote_not_found", "contact_email_on_another_page"]
    assert checked.source_urls["state"] == second.url
    assert MAILBOX not in str(checked.extraction)

    # The first page wins a tie.
    two = {"contact_email": MAILBOX, "mailing_address": ADDRESS}
    checked = check_contacts(two, first, second)
    assert kept_contacts(checked) == {"contact_email": MAILBOX}
    assert checked.source_urls["state"] == first.url


@pytest.mark.parametrize(
    ("method", "value", "kept"),
    [
        ("email", MAILBOX, True),
        ("online", PORTAL, True),
        ("mail", ADDRESS, True),
        ("mail", "Andrew Example Building, 5 Elm Dr. Exampleville, OH 43000", True),
        ("email", PORTAL, False),
        ("online", MAILBOX, False),
        ("mail", MAILBOX, False),
        (None, MAILBOX, False),
        ("email", "jane.doe@health.example.gov", False),
        ("mail", f"Jane Doe, {ADDRESS}", False),
        ("online", "http://forms.example.com/cmp", False),
    ],
)
def test_application_contact_fits_the_method(method, value, kept):
    applied = grant(application_method=method, application_contact=value)
    quotes = [title(), quote("application_contact", value, [0])]
    checked = check_answer(answer([applied], quotes=quotes), [office_page(value)])
    found = checked.extraction["opportunities"][0]["application_contact"]
    assert found == (value if kept else None)
    assert len(checked.extraction["evidence"]) == 1 + kept
    assert bool(checked.drops) != kept


@pytest.mark.parametrize(
    ("line", "links"),
    [
        (f"Apply at {PORTAL}/now", [0]),  # cut short
        (f"Apply at {PORTAL}-\nnow", [0]),
        ("Click here", [0]),
        (f"Apply at {PORTAL}", []),  # no grant named
    ],
)
def test_portal_must_be_written_out_and_linked(line, links):
    applied = grant(application_method="online", application_contact=PORTAL)
    quotes = [title(), quote("application_contact", PORTAL, links)]
    checked = check_answer(answer([applied], quotes=quotes), [office_page(line)])
    assert checked.extraction["opportunities"][0]["application_contact"] is None
    assert len(checked.extraction["evidence"]) == 1


def test_postcode_is_never_an_award():
    for line in ("Exampleville, IL 62761 (217) 555-0100", "Exampleville, IL 62761"):
        assert find_quote("62761", line) is None
        applied = grant(funding_max=62761)
        for text in ("62761", line, "IL 62761"):
            quotes = [title(), quote("funding_max", text, [0])]
            checked = check_answer(
                answer([applied], quotes=quotes), [office_page(line)]
            )
            assert checked.extraction["opportunities"][0]["funding_max"] is None


def test_every_contact_quote_left_out_is_counted():
    lines = (f"Email {MAILBOX}", f"Jane Doe, Director {MAILBOX}", "Example Agency")
    quotes = [quote("contact_email", line) for line in (*lines, "not there")]
    given = answer([grant()], quotes=[title(), *quotes], contact_email=MAILBOX)
    checked = check_answer(given, [office_page(*lines)])
    assert kept_contacts(checked) == {"contact_email": MAILBOX}
    assert checked.extraction["evidence"][1:] == quotes[:1]
    assert Counter(checked.drops) == {
        "person_in_quote": 2,
        "quote_not_found": 1,
    }


def test_mailbox_does_not_hide_a_longer_one_on_another_page():
    personal = f"jane.{MAILBOX}"
    applied = grant(application_method="email", application_contact=MAILBOX)
    quotes = [title(), quote("application_contact", personal, [0])]
    pages = [office_page(f"Email {MAILBOX}"), office_page(personal, url=f"{OFFICE}/2")]
    checked = check_answer(answer([applied], quotes=quotes), pages)
    assert "jane" not in str(checked)
    assert checked.extraction["opportunities"][0]["application_contact"] is None
    assert "person_in_quote" in checked.drops


@pytest.mark.parametrize(
    "url", ["https://[Zebra Doe]/contact", "https://a]b/contact", "https://x:y/contact"]
)
def test_malformed_address_is_refused_without_an_error(url):
    applied = grant(application_method="online", application_contact=url)
    quotes = [title(), quote("application_contact", url, [0])]
    quotes += [quote("contact_page_url", url), quote("intake_type", url, [0])]
    given = answer([applied], quotes=quotes, contact_page_url=url)
    checked = check_answer(given, [office_page(url)])
    assert checked.extraction["opportunities"][0]["application_contact"] is None
    assert kept_contacts(checked) == {}


# Names of people


def test_names_are_dropped_everywhere_and_counted_by_reason():
    line = "Contact Jane Doe for the budget."
    page = office_page(line, "Jane Doe, Director", "A budget is required.")
    given = answer(
        [
            grant("Jane Doe, Director"),
            grant(administering_agency="Office of Jane Doe"),
        ],
        [
            rule("Ask Jane Doe for a form.", quote="A budget is required."),
            rule("Budget.", quote=line),
        ],
        [
            title("Jane Doe, Director", 0),
            title("Example Grant", 1),
            quote("intake_type", line, [1]),
        ],
        agency="Jane Doe",
    )
    checked = check_answer(given, [page])
    assert "Doe" not in str(checked)
    (left,) = checked.extraction["opportunities"]
    assert (left["title"], left["administering_agency"]) == ("Example Grant", None)
    assert left["intake_type"] is None  # its only quote is gone
    assert checked.extraction["requirements"] == []
    assert Counter(checked.drops) == {
        "person_in_rule": 1,
        "person_in_evidence_quote": 1,
        "person_in_quote": 2,
        "intake_type_not_supported": 1,
        "title_not_supported": 1,
        "grant_without_title": 1,
        "person_in_administering_agency": 1,
        "person_in_agency": 1,
    }


def test_agency_must_be_on_a_page():
    checked = check_answer(answer([grant()], quotes=[title()], agency="Other"), PAGES)
    assert checked.extraction["state"]["agency"] is None
    assert checked.drops == ["agency_not_found"]


# Addresses


def test_each_item_gets_the_page_of_its_quote():
    given = answer(
        [grant(), grant("Second Grant"), grant("Third Grant")],
        [
            rule("Budget.", quote="A budget is required", grants=[2]),
            rule("Homes.", quote="Nursing homes may apply"),
        ],
        [
            quote("intake_type", "Letters of support are required", [0]),
            title(),
            title("Second Grant", 1),
        ],
    )
    urls = check_answer(given, PAGES).source_urls
    assert urls["requirements"] == [FORM, MAIN]
    assert urls["evidence"] == [FORM, MAIN, MAIN]
    # The title quote wins, a page order decides a tie, a rule is enough.
    assert urls["opportunities"] == [MAIN, MAIN, FORM]
