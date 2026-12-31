"""Quote check. Invented pages, and the expected answers of the saved test states."""

import copy
import json
import re
from collections import Counter
from decimal import Decimal
from itertools import combinations
from pathlib import Path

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
    """A grant without amounts, unless given."""
    return opportunity(title, **{"funding_min": None, "funding_max": None} | over)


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


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("from $1,000 to $5,000.50", {1000, Decimal("5000.50")}),
        ("up to $1.5 million", {1_500_000}),
        ("$50K or 3 thousand", {50_000, 3000}),
        ("50% of costs", set()),
        ("$25000", {25000}),
        ("$1.125 million", {1_125_000}),
        ("$1.1255 mil-\nlion or 0.0625 million", {1_125_500, 62_500}),
        ("$5.125 thou-\nsand", {5125}),
        ("$5.000 or 1.125", set()),
        ("$5,000/2 years", {5000, 2}),
        ("$5,000 7/1", {5000}),
        ("$5,000. 100 homes", {5000}),
        ("$5,000.00/2 years, $5,000.00, 100 homes", {5000}),
        ("$5000 M-F", {5000}),
        ("$500 K or $1.25 M", {500_000, 1_250_000}),
        ("$5,000 M-F", {5000}),
        ("$5 K¹", {5000}),
    ],
)
def test_amounts(text, expected):
    assert amounts(text) == expected


# Near misses: every cut of a page must give the full number or none


SPACES = (" ", "\u00a0", "\u2009", "\u202f", "\n", " \u200b")
FULL = {
    5000: ["5,000", "5,\u200b000", "5.0K", "5 thousand", "5 thou-\nsand", "5,000.00"],
    5_000_000: ["5 million", "5 mil-\nlion", "5 mil- lion", "5\u00a0million", "5M"]
    + ["5 mil\u00ad\nlion", "5-million", "5-\nmillion", "5,000,000", "5 M"],
}
# Not read as an amount at all, but never as the wrong one either.
UNREAD = [f"5{space}000" for space in SPACES]
UNREAD += [f"5{space}000{space}000" for space in SPACES]
UNREAD += ["5, 000", "5 ,000", "5'000", "5’000", "5.000", "5- 000", "5 billion"]
UNREAD += [
    "5 hundred",
    "5 bil-\nlion",
    "5 1/2 million",
    "5½",
    "5 1/2",
    "5 mil",
    "5%",
    "5 %",
]


@pytest.mark.parametrize(
    ("written", "value"),
    [(form, value) for value, forms in FULL.items() for form in forms]
    + [(form, None) for form in UNREAD],
)
@pytest.mark.parametrize("sign", ["$", ""])
def test_no_cut_of_a_page_gives_another_amount(sign, written, value):
    text = f"Awards of up to {sign}{written} per home."
    read = set()
    for start, end in combinations(range(len(text) + 1), 2):
        if found := find_quote(text[start:end], text):
            read |= amounts(found) | amounts(text[start:end])
    assert read == (set() if value is None else {value})


def test_space_before_other_digits_does_not_cut_a_number():
    assert find_quote("due April 1", "due April 1 2027") == "due April 1"
    assert find_quote("up to $5", "up to $5 1000 times") == "up to $5"
    assert amounts("5,000 100,000 25") == {5000, 100_000, 25}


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
    return quotes + [item["evidence_quote"] for item in known["requirements"]]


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


@pytest.mark.parametrize("state", ALL_STATES)
def test_expected_answers_lose_only_contacts(state):
    known = expected_answer(state)
    checked = check_answer(known, _saved_pages(STATES / state))
    assert checked.drops == []

    contacts = {
        *("contact_email", "contact_phone", "mailing_address"),
        *("contact_page_url", "application_contact"),
    }
    wanted = copy.deepcopy(known)
    for item in wanted["opportunities"]:
        item["application_contact"] = None
    wanted["state"] |= dict.fromkeys(contacts - {"application_contact"})
    wanted["evidence"] = [e for e in wanted["evidence"] if e["field"] not in contacts]
    assert checked.extraction == wanted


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
        ("from 1,000 dol-\nlars to $5,000", 5000, None),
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
        ("Minimum award $0", "From $1,000 to $5,000", 5000, 0),  # stated directly
        ("Minimum award 0", "Maximum award $5,000", 5000, 0),
        ("$0 to $5,000", "$0 to $5,000", 5000, 0),
        ("$0 to $6,000 by topic", None, None, 0),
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


def test_contacts_are_removed_and_not_counted():
    text = "Write to grants@example.org"
    quotes = [quote("application_contact", text, [0]), quote("contact_email", text)]
    given = answer([grant()], quotes=[title(), *quotes], contact_email="a@example.org")
    checked = check_answer(given, [*PAGES, Page(FORM, text)])
    assert checked.drops == []
    assert checked.extraction["opportunities"][0]["application_contact"] is None
    assert checked.extraction["state"] == answer()["state"]
    assert [e["field"] for e in checked.extraction["evidence"]] == ["title"]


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
