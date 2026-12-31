"""The check for people. Every name, address and number is invented."""

import pytest
from test_evidence import ALL_STATES, STATES, expected_answer

from cmprp.evidence import Page
from cmprp.extract import _saved_pages
from cmprp.people import PHONE, Offices, is_address, plain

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
        "Email the form to cmp@example.gov by May 1, 2027.",
        "Mail it to 5 N. Elm Street, Exampleville, OH 43000",
        "Apply at https://forms.example.com/Jane by May 1",
    ],
)
def test_buildings_offices_programs_and_laws_are_no_person(text):
    assert not offices().shows_person(text)


def test_acronym_is_known_when_a_page_explains_it():
    text = "Contact OHFLAC with questions."
    assert offices().shows_person(text)
    assert not offices("the Office of Licensure (OHFLAC)").shows_person(text)


@pytest.mark.parametrize(
    "text",
    [
        "Jane Doe",  # nothing next to the name
        "contact jane doe",  # no capitals
        "Contact Virginia",  # a first name that is also a state
        "Projects of Jane Doe and Maria Roe",
        "Jane Doe has worked for many years with the agency as its director",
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


# Phone numbers

FORMATS = [NUMBER, "217-555-0100", "217.555.0100", "217 555 0100", "2175550100"]
FORMATS += ["1-217-555-0100", "+1 (217) 555-0100", "(217)555-0100"]


@pytest.mark.parametrize("number", FORMATS)
@pytest.mark.parametrize(
    ("line", "kept"),
    [
        ("Phone: {}", True),
        ("Commission Switchboard\n{}\nLast Updated: May 1, 2027", True),
        ("5 Elm Street\nExampleville, Ohio 43000\n{}\ncmp@example.gov", True),
        ("Jane Doe {}", False),
        ("Jane Doe\nProgram Office\n{}", False),
        ("Jane Grant\n{}", False),
        ("Maria: {}", False),
        ("MARIA {}", False),
        ("{} (Jane)", False),
        ("{}\nJane Doe", False),
        ("Ms. Doe can be reached at {}", False),
        ("Program Coordinator: {}", False),
        ("jane.doe@example.gov {}", False),
        ("{} jane.doe@example.gov", False),
        ("Direct: {}", False),
        ("Cell {}", False),
        ("{} ext. 12", False),
        ("{} x12", False),
        ("12{}", False),
        ("{}5", False),
        ("{}-55", False),
        ("Phone: {0}\n\nOffice of Care\nJane Doe\n{0}", False),  # any place counts
    ],
)
def test_office_phone(number, line, kept):
    assert offices(line.format(number)).is_office_phone(number) == kept


def test_phone_must_be_on_a_page():
    assert not offices("Phone: (217) 555-0199").is_office_phone(NUMBER)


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
        f"5 Elm Street, Jane Doe, {CITY}",
        f"5 Elm Street Jane Doe {CITY}",
        *("5 Elm Street, Exampleville, OH 4300", "5 Elm Street, Exampleville, OH"),
        *("5 Elm Street, Exampleville 43000", CITY),
        *(f"5 Elm Street, {CITY} {NUMBER}", f"cmp@example.gov, 5 Elm Street, {CITY}"),
    ],
)
def test_other_address(address):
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
    pages: list[Page] = _saved_pages(STATES / state)
    office = Offices([page.url for page in pages], [page.text for page in pages])
    known = expected_answer(state)
    texts = [grant["title"] for grant in known["opportunities"]]
    texts += [item["quote"] for item in known["evidence"]]
    for item in known["requirements"]:
        texts += [item["requirement"], item["evidence_quote"]]
    assert [text for text in texts if office.shows_person(text)] == []


def test_office_numbers_of_the_saved_pages_are_kept():
    for state, number in (("IL", "(217) 782-5180"), ("IN", "(317) 233-7442")):
        texts = [page.text for page in _saved_pages(STATES / state)]
        assert any(number in PHONE.findall(plain(text)) for text in texts)
        assert offices("\n".join(texts)).is_office_phone(number)
