"""Quote check. Invented pages, and the expected answers of the saved test states."""

import copy
import json
import re
from collections import Counter
from decimal import Decimal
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
    ],
)
def test_amounts(text, expected):
    assert amounts(text) == expected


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
