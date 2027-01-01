"""The check for people. Every name, address and number is invented."""

from itertools import product

import pytest
from test_evidence import ALL_STATES, STATES, without_lost_rules

from cmprp.extract import _saved_pages
from cmprp.people import (
    _CREDENTIALS,
    _HONORIFICS,
    _JOBS,
    _REACH,
    _STREETS,
    Offices,
    is_address,
    is_web_address,
    may_hold_phone,
    one_line,
    whole,
)

SITE = "https://health.example.org/cmp"
NUMBER = "(217) 555-0100"


def offices(text: str = "") -> Offices:
    return Offices([SITE], [text])


# Names


@pytest.mark.parametrize(
    "text",
    [
        # a title or a credential
        *("Ms. Doe reviews it.", "Mr Doe reviews it.", "MS. DOE reviews it."),
        *("ms. doe reviews it.", "Mrs. Grant reviews it.", "Dr. Zoë Łucka"),
        *("Jane Doe, RN", "Jane Doe RN, BSN", "Jane Doe, Ph.D.", "Jane Doe, R.N."),
        # a job
        *("Jane Doe, Program Director", "JANE DOE, DIRECTOR", "Director Doe"),
        *("Program Director: Jane Doe", "Jane Doe (Director)", "J. Doe, Manager"),
        *("Jane M. Doe | Specialist", "Doe, Jane - Coordinator", "Maria, manager"),
        *("Jane O'Doe, Specialist", "Jane Doe-Roe, Analyst", "Director/Jane Doe"),
        *("Maria de la Doe, Administrator", "Senator Jane Doe"),
        *("Jane Doe is the administrator.", "The administrator is Jane Doe."),
        *("Jane Doe, who serves as program manager, can help.",),
        # words of the pages or months as names
        *("Jane Grant, Grants Manager", "Grace Grant, Director"),
        *("Virginia Doe, Director", "April Doe, Director", "Contact May Doe"),
        # after "contact" and the like
        *("Contact Maria for help.", "Contact us: Maria", "CONTACT MARIA"),
        *("Contact MARIA", "Contact Person: Jane Doe", "Jane Doe, Program Contact"),
        *("Attn: Jane Doe", "attn Jane Doe", "Send it to the attention of Jane Doe."),
        *("c/o Jane Doe", "C/O Jane Doe", "Email Jane Doe the form.", "Call Maria"),
        *("Contact the office. Ask for Jane.", "Contact the CMP team (Jane)"),
        *("Submit it to Maria.", "Reviewed by Jane Doe"),
        # broken text
        *("Ja-\nne Doe, Dir-\nector", "Jane\u00a0Doe,\u200b Director"),
        # a personal email or phone number
        *("Send to jane.doe@example.gov", "Send to cmp@example.com"),
        *("jane.doe [at] example.gov", "jane.doe (at) example.gov"),
        *("Call 555-0100", f"Call {NUMBER}"),
    ],
)
def test_text_shows_a_person(text):
    assert offices().shows_person(text)


@pytest.mark.parametrize(
    "text",
    [
        "Submit it to the Director of the Office of Health Facility Licensure.",
        "The Secretary of the Cabinet for Health and Family Services approves it.",
        "Contact the Louisiana Department of Health.",
        "Contact your State Survey Agency.",
        "Attn: Office of Licensure and Certification",
        "Example Memorial Fund, Andrew Example Building",
        "the Elder Justice Act and the Affordable Care Act",
        "Nursing Home Administrator License",
        "registered nurses (RNs) and nursing assistants (CNAs)",
        "Mail it to 5 N. Elm Street, Exampleville, OH 43000",
        "Apply at https://forms.example.com/Jane by May 1",
    ],
)
def test_buildings_offices_programs_and_laws_are_no_person(text):
    assert not offices().shows_person(text)


def test_acronym_is_known_when_a_page_explains_it():
    text = "Contact OHFLAC with questions."
    assert offices().shows_person(text)
    full = "the Office of Health Facility Licensure and Certification (OHFLAC)"
    assert not offices(full).shows_person(text)
    for page in ("the director (OHFLAC)", "the Office of Licensure (OHFLAC)"):
        assert offices(page).shows_person(text)


@pytest.mark.parametrize(
    "text",
    [
        "Jane Doe",  # nothing next to the name
        "contact jane doe",  # no capitals
        "Virginia, Director",  # a first name that is also a state
        "Projects of Jane Doe and Maria Roe",
    ],
)
def test_what_the_check_cannot_see(text):
    """Known gaps, written down so that a change is noticed."""
    assert not offices().shows_person(text)


def test_bare_name_is_seen_next_to_a_contact_or_as_an_agency():
    assert offices().shows_person("Jane Doe", bare=True)
    assert not offices().shows_person("Exampleville Office of Aging", bare=True)


# Emails


@pytest.mark.parametrize(
    "name",
    [
        *("cmp", "INCMP", "slcrcmp", "DPH.HCR.CMPGRANT", "cmp-grants", "cmp2"),
        *("health", "licensing", "nursinghomes", "healthfacilities", "ltc.info"),
    ],
)
def test_office_mailbox(name):
    assert offices().is_mailbox(f"{name}@example.gov")


@pytest.mark.parametrize(
    "name",
    [
        *("jane.doe", "jdoe", "jane", "jane.cmp", "j.doe.cmp", "janedoecmp"),
        *("mark.cmp", "lynch.cmp", "jane_health", "info.jane", "jane+cmp"),
        *("jane.grant", "jgrant", "jgrants", "grant", "jhealth", "office", "xyz"),
    ],
)
def test_other_mailbox(name):
    assert not offices().is_mailbox(f"{name}@example.gov")


@pytest.mark.parametrize(
    ("host", "official"),
    [
        *(("a.example.gov", True), ("example.oh.us", True), ("EXAMPLE.GOV", True)),
        ("health.example.org", True),  # the host of a page of this state
        *(("example.org", False), ("example.com", False), ("examplegov", False)),
        *(("example.gov.example.com", False), ("examplegov.com", False)),
    ],
)
def test_official_host(host, official):
    assert offices().is_mailbox(f"cmp@{host}") == official


# Addresses

CITY = "Exampleville, OH 43000"


@pytest.mark.parametrize(
    "address",
    [
        f"5 Elm Street {CITY}",
        f"2 N. Elm Street #4A {CITY}-1234",
        f"P.O. Box 12, {CITY}",
        f"Office of Long-Term Care, 5 Elm Dr., Suite 5, {CITY}",
        f"Andrew Example Building, 9th Floor 5 Elm Street {CITY}",
        f"State Capitol Complex Building 6, Suite 825 {CITY}",
        "5 East Elm Street, Exampleville, Ohio. 43000",
        "5 Elm Street, Salt Lake City, UT 84000",
    ],
)
def test_office_address(address):
    assert is_address(address)


@pytest.mark.parametrize(
    "address",
    [
        *(f"Jane Doe, 5 Elm Street, {CITY}", f"Jane Doe 5 Elm Street, {CITY}"),
        *(f"jane doe, 5 Elm Street, {CITY}", f"Dr. Doe, 5 Elm Street, {CITY}"),
        *(f"Attn: Jane Doe, 5 Elm Street, {CITY}", f"Jane Lane, 5 Elm Street, {CITY}"),
        f"Office of Care, Jane Doe, 5 Elm Street, {CITY}",
        f"Office of Care Jane Doe 5 Elm Street, {CITY}",
        *(f"5 Elm Street, Jane Doe, {CITY}", "5 Elm Street, Jane Doe, OH 43000"),
        f"5 Elm Street, Jane {CITY}",
        f"5 Elm Street Jane Doe {CITY}",
        *("5 Elm Street, Exampleville, OH 4300", "5 Elm Street, Exampleville, OH"),
        *("5 Elm Street, Exampleville 43000", CITY),
        *(f"5 Elm Street, {CITY} {NUMBER}", f"cmp@example.gov, 5 Elm Street, {CITY}"),
    ],
)
def test_other_address(address):
    assert not is_address(address)


@pytest.mark.parametrize("who", ["Virginia Grant", "Grant Page", "Virginia", "Grant"])
def test_address_with_known_words_that_may_be_a_person_is_refused(who):
    for address in (
        f"{who}, 5 Elm Street, {CITY}",
        f"{who} 5 Elm Street, {CITY}",
        f"5 Elm Street, {who}, {CITY}",
        f"Office of Care, {who}, 5 Elm Street, {CITY}",
    ):
        assert not is_address(address)


# Exceptions that a person could hide behind


@pytest.mark.parametrize("sign", ["Dr", "DR", "dr", "MD", "Rev", "RN", "Director"])
@pytest.mark.parametrize("number", ["1. ", "5 ", "12 N. ", "(2) ", "3) ", "2026 "])
def test_number_does_not_turn_a_sign_into_a_street(number, sign):
    for text in (
        f"{number}{sign}. Jane Doe must approve.",
        f"{number}Jane Doe, {sign}. must approve.",
        f"{number}Jane Doe {sign} 5 must approve.",
        f"Jane Doe, {sign} {number}must approve.",
    ):
        assert offices().shows_person(text), text


@pytest.mark.parametrize("street", sorted(_STREETS))
def test_street_word_does_not_hide_a_name(street):
    for word in (street, street.title(), street.upper()):
        assert offices().shows_person(f"1. Director: Jane Doe. {word} the form")
        assert offices().shows_person(f"5 Jane Doe {word}, Director")


@pytest.mark.parametrize(
    "text",
    [
        *("Contact April 217-555-0100", "Ask May 555", "Contact April 43 forms"),
        *("Contact Virginia for help", "Ask Georgia.", "Director: Grant", "c/oDOE"),
        *("Contact April 5 days before", "+44 12345-6789", "Jane Doe cmp@example.gov"),
        *("https://example.gov/contact Jane Doe", "https://example.gov/director.Jane"),
    ],
)
def test_months_known_words_and_postcodes_hide_no_person(text):
    assert offices("Email cmp@example.gov").shows_person(text)


# What `may_hold_phone` leaves out. Each may stand anywhere around a name.
NO_PHONES = ["MD 12345-6789", "Maryland 12345-6789", "$5,000", "$1,000 - $5,000,000"]
NO_PHONES += ["$5000000", "1/13/2026", "2026-2027", "May 1, 2027", "Sept. 2nd, 2026"]
NO_PHONES += ["8:00-10:30", "10:30"]


@pytest.mark.parametrize("number", NO_PHONES)
def test_number_that_is_no_phone_hides_no_word(number):
    assert not may_hold_phone(number)
    for text in (
        f"Jane Doe, {number} must approve. Call us.",
        f"Director {number} Jane Doe must approve.",
        f"Jane {number} Doe, RN must approve.",
        f"{number} Dr. Doe must approve.",
        f"Contact {number}, Jane",
        f"Send it to {number} Jane by mail.",
    ):
        assert offices().shows_person(text), text
    if number[0] == "M" and "-" in number:
        assert offices().shows_person(f"Jane Doe, MD {number[-10:]} must approve.")


def test_known_word_in_a_longer_name_is_no_person():
    assert not offices().shows_person("Contact Virginia Medicaid or the Grant Office.")


def test_acronym_must_fit_the_words_before_it():
    page = "Ask the office (MARIA)."
    assert offices(page).shows_person("Contact MARIA for help.")


@pytest.mark.parametrize("name", ["jd.cmp", "ng.cmp", "jdcmp", "cmp-jd", "ng.health"])
def test_two_initials_are_no_office(name):
    assert not offices().is_mailbox(f"{name}@example.gov")


# Every sign with every separator, on both sides, in every case

SEPARATORS = [" ", ", ", ",", ": ", ":", " - ", "-", "\u2014", " \u2013 ", "/", " / "]
SEPARATORS += [
    "|",
    " (",
    "\n",
    "\n\n",
    ".",
    ". ",
    "; ",
    "_",
    "\u00b7",
    " \u2022 ",
    "\t",
]
SEPARATORS += [
    "\u00a0",
    " \u200b",
    "\u00ad",
    "...",
    " is ",
    " of the office ",
    ">",
    "-\n",
]
SIGNS = sorted(_JOBS | _CREDENTIALS | _REACH | _HONORIFICS)
SIGNS += ["Ph.D.", "R.N.", "M. D.", "e-mail", "c/o", "program director"]
NAMES = ["Jane Doe", "JANE DOE", "Jane", "DOE", "Doe, Jane", "J. Doe", "Jane O'Doe"]
NAMES += ["Jane Doe-Roe", "Jane\nDoe", "Zo\u00eb \u0141ucka", "Jane Grant"]


@pytest.mark.parametrize("separator", SEPARATORS)
def test_every_sign_shows_a_person_on_both_sides(separator):
    office = offices()
    for sign, name in product(SIGNS, NAMES):
        for written in (sign.lower(), sign.upper(), sign.title()):
            for text in (written + separator + name, name + separator + written):
                assert office.shows_person(text), text
                assert office.shows_person(f"The form is due. {text}. A budget."), text


def test_sign_and_name_may_stand_far_apart():
    middle = "has worked for many years with the agency and is now its"
    assert offices().shows_person(f"Jane Doe {middle} director")
    assert offices().shows_person(f"The director {middle} head, Jane Doe")


@pytest.mark.parametrize("text", ["Jane DoeDirector", "JANE DOEDirector"])
def test_lost_space_between_words(text):
    assert offices().shows_person(text)


# Phone numbers, and emails that only look like an office's

FORMATS = [NUMBER, "217-555-0100", "217.555.0100", "217 555 0100", "2175550100"]
FORMATS += ["1-217-555-0100", "+1 (217) 555-0100", "(217)555-0100"]

EXTENSIONS = ["x123", " x123", " x 123", "ext123", " ext123", " ext. 123", ", ext 123"]
EXTENSIONS += [" extension 123", " (ext. 123)", " EXT 123", "X123", " #123", ";123"]
EXTENSIONS += ["-123", " 123", "\nx123", "\next. 123", "/123", ".123", "abc", " Extn 5"]


@pytest.mark.parametrize("extension", EXTENSIONS)
@pytest.mark.parametrize("number", FORMATS)
def test_no_phone_number_is_kept_with_or_without_an_extension(number, extension):
    for text in (f"Phone: {number}{extension}", f"Office: {number}", number):
        assert offices(text).shows_person(text)


@pytest.mark.parametrize("number", FORMATS)
def test_no_accepted_value_holds_a_phone_number(number):
    assert not is_address(f"Office of Care, {number} Elm Street, {CITY}")
    assert not is_address(f"5 Elm Street, Suite {number}, {CITY}")
    digits = "".join(filter(str.isdigit, number))
    for part in (digits, f"{digits[-10:-7]}-{digits[-7:]}"):
        assert not is_web_address(f"https://example.gov/contact/{part}")


@pytest.mark.parametrize(
    "number",
    [
        *("555-0100", "555 0100", "555.0100", "5550100", "217 - 555 - 0100"),
        *("217\n555\n0100", "(217)\n555-0100", "217_555_0100", "217/555/0100"),
        *("217\u2013555\u20130100", "+44 20 5555 0100", "Phone217-555-0100"),
        *("2 1 7 5 5 5 0 1 0 0", "217,555,0100", "217.555.0100x5", "1.217.555.0100"),
    ],
)
def test_any_long_number_may_be_a_phone(number):
    assert offices().shows_person(f"Use {number} for the form.")


@pytest.mark.parametrize(
    "text",
    [
        *("from $5,000 to $1,000,000", "$1,000,000", "$5,000-$10,000", "$5000000"),
        *(
            "due 1/13/2026 or 2026-2027",
            "August 31, 2026 3. Deadline September 2, 2026",
        ),
        *("Exampleville, OH 43000-1234", "from 8:00-10:30", "42 CFR 488.433"),
    ],
)
def test_sums_dates_and_postcodes_are_no_phone(text):
    assert not offices().shows_person(text)


@pytest.mark.parametrize(
    "text",
    [
        *(
            "jane.doe@health.example.gov",
            "jane.\ncmp@example.gov",
            "jane-\ncmp@example.gov",
        ),
        *("jane_ cmp@example.gov", "jane. cmp@example.gov", "cmp @example.gov"),
        *("cmp@ example.gov", "cmp@\nexample.gov", "cmp@example.gov.\nexample"),
        *("jane/cmp@example.gov", "x@cmp@example.gov", "cmp@example.gov@x", "@jane"),
        *(
            "jane\u200b.cmp@example.gov",
            "jane\uff20example.gov",
            "jane.doe at example.gov",
        ),
    ],
)
def test_only_a_whole_office_mailbox_is_harmless(text):
    """Also when the office's own mailbox is on another page."""
    pages = ["Email cmp@example.gov", text]
    office = Offices([SITE, SITE], pages)
    assert office.shows_person(text)
    assert not whole("cmp@example.gov").search(one_line(text))
    assert not office.shows_person("Email cmp@example.gov by May 1, 2027.")


def test_mailbox_that_no_page_shows_is_personal():
    assert offices().shows_person("Email the form to cmp@example.gov.")


@pytest.mark.parametrize("sign", ["Attn:", "c/o", "Director", "Ms.", "RN", "Contact"])
@pytest.mark.parametrize("name", ["Jane Doe", "Jane", ""])
def test_address_with_a_sign_is_refused(sign, name):
    for address in (
        f"{sign} {name}, 5 Elm Street, Exampleville, OH 43000",
        f"5 Elm Street, {sign} {name}, OH 43000",
        f"5 Elm Street, {sign} {name}, Exampleville, OH 43000",
    ):
        assert not is_address(address)


# Contact pages


@pytest.mark.parametrize(
    ("url", "kept"),
    [
        ("https://example.gov/contact", True),
        ("https://www.health.example.org/dph/contact-us.html", True),
        ("https://example.gov/contact/jane-doe", False),
        ("https://example.gov/contact?name=jane", False),
        ("https://example.gov/about", False),
        ("https://example.com/contact", False),
        ("http://example.gov/contact", False),
    ],
)
def test_contact_page(url, kept):
    assert offices().has_form("contact_page_url", url) == kept


# The saved test states


@pytest.mark.parametrize("state", ALL_STATES)
def test_no_expected_rule_quote_or_title_shows_a_person(state):
    pages = _saved_pages(STATES / state)
    office = Offices([page.url for page in pages], [page.text for page in pages])
    known = without_lost_rules(state)
    texts = [grant["title"] for grant in known["opportunities"]]
    texts += [item["quote"] for item in known["evidence"]]
    for item in known["requirements"]:
        texts += [item["requirement"], item["evidence_quote"]]
    assert [text for text in texts if office.shows_person(text)] == []
