"""The date rule: quotes in, dates and status out. All quotes are synthetic."""

from datetime import date, timedelta

import pytest

from cmprp.dates import grant_dates, read_quote, status

OPEN, CLOSE = "open_date", "close_date"


def on(text: str) -> date:
    return date.fromisoformat(text)


def dates(release: str, intake: str | None, *quotes: tuple[str, str]) -> tuple:
    """Opening, its basis, closing, its basis, status."""
    readings = [r for field, text in quotes if (r := read_quote(field, text))]
    row = grant_dates(readings, intake, on(release))
    assert list(row) == [OPEN, CLOSE, f"{OPEN}_basis", f"{CLOSE}_basis", "status"]
    return (
        str(row[OPEN]) if row[OPEN] else None,
        row[f"{OPEN}_basis"],
        str(row[CLOSE]) if row[CLOSE] else None,
        row[f"{CLOSE}_basis"],
        row["status"],
    )


UNKNOWN = (None, "unknown", None, "unknown", "unknown")


# Reading a quote


APRIL_1 = (2026, 4, 1)
MARCH_TO_APRIL = ((2026, 3, 1), (2026, 4, 30))


@pytest.mark.parametrize(
    "text",
    [
        "April 1, 2026",
        "April 1 2026",
        "APRIL 1, 2026",
        "Apr. 1, 2026",
        "Apr 1, 2026",
        "1 April 2026",
        "1st April 2026",
        "April 1st, 2026",
        "4/1/2026",
        "04/01/2026",
        "2026-04-01",
        "Wednesday, April 1, 2026.",
        "April 1, 2026 - 5:00 p.m.",
        "5:00 p.m. (Central Time) on April 1, 2026",
    ],
)
def test_quote_that_is_only_a_date(text):
    assert read_quote(OPEN, text) == (APRIL_1, None)
    assert read_quote(CLOSE, text) == (None, APRIL_1)


@pytest.mark.parametrize("text", ["April 1", "Apr. 1st", "1 April", "April 1, 5:00 pm"])
def test_month_and_day_without_a_year(text):
    assert read_quote(OPEN, text) == ((None, 4, 1), None)


@pytest.mark.parametrize(
    ("text", "month"),
    [
        ("Jan. 5", 1),
        ("Feb. 5", 2),
        ("Mar. 5", 3),
        ("May 5", 5),
        ("June 5", 6),
        ("Jul. 5", 7),
        ("Aug. 5", 8),
        ("Sept. 5", 9),
        ("September 5", 9),
        ("Oct. 5", 10),
        ("Nov. 5", 11),
        ("December 5", 12),
    ],
)
def test_month_names(text, month):
    assert read_quote(OPEN, text) == ((None, month, 5), None)


@pytest.mark.parametrize(
    ("field", "text", "expected"),
    [
        # Closing cues
        (CLOSE, "Applications must be received by April 1, 2026", APRIL_1),
        (CLOSE, "due by 5:00 p.m. on Friday, April 1, 2026", APRIL_1),
        (CLOSE, "Application Deadline April 1, 2026", APRIL_1),
        (CLOSE, "Deadline for Applications 2:00 p.m. April 1, 2026", APRIL_1),
        (CLOSE, "The submission deadline is April 1, 2026 at noon", APRIL_1),
        (CLOSE, "Due date: 4/1/2026", APRIL_1),
        (CLOSE, "The deadline to apply is April 1, 2026", APRIL_1),
        (CLOSE, "FY 2027 applications are due April 1, 2026", APRIL_1),
        (CLOSE, "Submit on or before April 1, 2026", APRIL_1),
        (CLOSE, "no later than close of business April 1, 2026", APRIL_1),
        (CLOSE, "The application period closes on April 1, 2026", APRIL_1),
        (CLOSE, "Applications are accepted through April 1, 2026", APRIL_1),
        (CLOSE, "Open until April 1, 2026", APRIL_1),
        # Ordinary endings
        (CLOSE, "Received by April 1, 2026, to be considered for funding", APRIL_1),
        (CLOSE, "Due April 1, 2026 at 5:00 p.m. (Central Time), Wednesday", APRIL_1),
        (CLOSE, "Due April 1, 2026. Late forms will not be accepted.", APRIL_1),
        (CLOSE, "Submit on or before April 1, 2026 by email.", APRIL_1),
        (OPEN, "Opens April 1, 2026 for nursing homes and nonprofits", APRIL_1),
        (CLOSE, "Due April 1, 2026. The April 1 deadline is final.", APRIL_1),
        (CLOSE, "Due April 1, 2026. Late forms will not be read.", APRIL_1),
        (CLOSE, "Applications are due April 1 each year", (None, 4, 1)),
        # Opening cues
        (OPEN, "The application portal opens April 1, 2026", APRIL_1),
        (OPEN, "Opening date: April 1, 2026", APRIL_1),
        (OPEN, "Applications will be accepted beginning April 1, 2026", APRIL_1),
        (OPEN, "Applications are accepted from April 1, 2026", APRIL_1),
        (OPEN, "Submit on or after April 1, 2026", APRIL_1),
        (OPEN, "Forms are available on April 1, 2026", APRIL_1),
        # A date with no cue for its field
        (OPEN, "Applications are open until April 1, 2026", None),
        (CLOSE, "The portal opens April 1, 2026", None),
        (CLOSE, "The April 1, 2026 deadline", None),
        (CLOSE, "Applications must arrive before April 1, 2026", None),
        (CLOSE, "Submit before 11:00 a.m. on April 1, 2026", None),
        (OPEN, "Applications are accepted after April 1, 2026", None),
        (CLOSE, "Applications are due 30 days following April 1, 2026", None),
        (CLOSE, "Due within 60 days of April 1, 2026", None),
        (OPEN, "Opens 30 days from April 1, 2026", None),
        (CLOSE, "Meeting held April 1, 2026", None),
        # Text after the date that changes its meaning
        (
            CLOSE,
            "Due April 1, 2026 or within 30 days of notice, whichever is later",
            None,
        ),
        (CLOSE, "Due April 1, 2026 (Round 1) and 10-01-26 (Round 2)", None),
        (CLOSE, "Due April 1, 2026 and in October", None),
        (CLOSE, "Due April 1, 2026 and quarterly thereafter", None),
        (CLOSE, "Due April 1, 2026, with a grace period of two weeks", None),
        (CLOSE, "The deadline of April 1, 2026 no longer applies", None),
        (CLOSE, "Due April 1, 2026 while funds last", None),
        (CLOSE, "Open until April 1, 2026 or until funds run out", None),
        (CLOSE, "Due on or about April 1, 2026", None),
        # The same before the date
        (CLOSE, "Due 30 days after notice or by April 1, 2026", None),
        (CLOSE, "Whichever is later: 30 days after notice, by April 1, 2026", None),
        (CLOSE, "Unless funds run out, applications are due April 1, 2026", None),
        (CLOSE, "Round 1 is due 10-01-26, round 2 is due April 1, 2027", None),
        # Refused whatever the cue
        (CLOSE, "The deadline was extended to April 1, 2026", None),
        (CLOSE, "Due April 1, 2026, extended until further notice", None),
        (CLOSE, "The April 1, 2026 deadline has been extended", None),
        (CLOSE, "Due April 1, 2026 (tentative)", None),
        (OPEN, "Expected to open April 1, 2026", None),
        (CLOSE, "must be submitted before 12:00 a.m. on April 1, 2026", None),
        (CLOSE, "Due by 12:00 a.m. on April 1, 2026", None),
        (CLOSE, "Due by midnight, April 1, 2026", None),
        (CLOSE, "Applications will not be accepted until April 1, 2026", None),
        (CLOSE, "2026 deadline: April 1", None),
        (CLOSE, "FY26 applications are due April 1", None),
        (CLOSE, "Due April 1 and 15", None),
        (CLOSE, "Due April 1, second round due 10/1", None),
    ],
)
def test_realistic_phrasings(field, text, expected):
    got = read_quote(field, text)
    if expected is None:
        assert got is None
    else:
        assert got == ((expected, None) if field == OPEN else (None, expected))


@pytest.mark.parametrize(
    ("text", "start", "end"),
    [
        ("March 1 to April 30", (None, 3, 1), (None, 4, 30)),
        ("March 1, 2026 – April 30, 2026", *MARCH_TO_APRIL),
        ("3/1/2026-4/30/2026", *MARCH_TO_APRIL),
        ("March 1 through April 30, 2026", (None, 3, 1), (2026, 4, 30)),
        ("November 1, 2026 to January 31", (2026, 11, 1), (None, 1, 31)),
        ("Monday, March 1 to Friday, April 30", (None, 3, 1), (None, 4, 30)),
        ("Applications are accepted March 1, 2026 to April 30, 2026", *MARCH_TO_APRIL),
        ("Open from March 1, 2026 until April 30, 2026 only", *MARCH_TO_APRIL),
        ("Application window: 3/1/2026 - 4/30/2026", *MARCH_TO_APRIL),
        ("Round 1: March 1, 2026 to April 30, 2026", *MARCH_TO_APRIL),
        (
            "Opens March 1, 2026 at 8:00 a.m. to April 30, 2026 at 5:00 p.m.",
            *MARCH_TO_APRIL,
        ),
        ("April 1, 2026 to April 1, 2026", APRIL_1, APRIL_1),
    ],
)
@pytest.mark.parametrize("field", [OPEN, CLOSE])
def test_range_gives_both_ends(field, text, start, end):
    assert read_quote(field, text) == (start, end)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "April",
        "April 2026",
        "60 days after the notice",
        "within 60 days after April 1, 2026",
        "April 1, 2026 and May 1, 2026",
        "March 1 to April 30 July 1 to August 31",
        "February 30, 2026",
        "February 29, 2027",
        "April 31",
        "13/4/2026",
        "April 1-30, 2026",
        "April 1 and 15",
        "1 to 30 April 2026",
        "5-30 April 2026",
        "5:30 April 2026",
        "4/1",
        "4/1/26",
        "3/1 to 4/30/2026",
        "June 1 through August 2026",
        "The deadline moved from April 1, 2026 to May 1, 2026",
        "Projects run July 1, 2026 to June 30, 2027",
    ],
)
@pytest.mark.parametrize("field", [OPEN, CLOSE])
def test_quotes_that_are_not_used(field, text):
    assert read_quote(field, text) is None


# Boundary days


@pytest.mark.parametrize(
    ("release", "expected"),
    [
        ("2026-02-28", "upcoming"),
        ("2026-03-01", "open"),
        ("2026-04-30", "open"),
        ("2026-05-01", "closed"),
    ],
)
@pytest.mark.parametrize("intake", [None, "one_time", "annual_cycle"])
def test_stated_window_boundaries(release, expected, intake):
    quotes = ((OPEN, "March 1, 2026"), (CLOSE, "April 30, 2026"))
    window = ("2026-03-01", "stated", "2026-04-30", "stated")
    assert dates(release, intake, *quotes) == (*window, expected)


@pytest.mark.parametrize(
    ("release", "year", "expected"),
    [
        ("2026-02-28", 2026, "upcoming"),
        ("2026-03-01", 2026, "open"),
        ("2026-04-30", 2026, "open"),
        ("2026-05-01", 2027, "upcoming"),
    ],
)
def test_yearly_window_boundaries(release, year, expected):
    got = dates(release, "annual_cycle", (OPEN, "March 1"), (CLOSE, "April 30"))
    assert got == (f"{year}-03-01", "derived", f"{year}-04-30", "derived", expected)


@pytest.mark.parametrize(
    ("release", "year", "expected"),
    [
        ("2026-10-31", 2026, "upcoming"),
        ("2026-11-01", 2026, "open"),
        ("2027-01-31", 2026, "open"),
        ("2027-02-01", 2027, "upcoming"),
    ],
)
def test_window_across_the_year_end(release, year, expected):
    got = dates(release, "annual_cycle", (OPEN, "November 1 to January 31"))
    window = (f"{year}-11-01", "derived", f"{year + 1}-01-31", "derived")
    assert got == (*window, expected)


# Choosing the dates


@pytest.mark.parametrize("intake", [None, "one_time", "rolling"])
def test_no_year_and_no_yearly_pattern_is_unknown(intake):
    got = dates("2026-03-15", intake, (OPEN, "March 1"), (CLOSE, "April 30"))
    assert got[:4] == UNKNOWN[:4]
    assert got[4] == ("open" if intake == "rolling" else "unknown")


@pytest.mark.parametrize("intake", [None, "annual_cycle"])
def test_year_comes_from_the_other_end(intake):
    before = dates("2026-06-01", intake, (OPEN, "May 1"), (CLOSE, "April 30, 2026"))
    assert before == ("2025-05-01", "derived", "2026-04-30", "stated", "closed")
    after = dates("2026-06-01", intake, (OPEN, "May 1, 2026"), (CLOSE, "April 30"))
    assert after == ("2026-05-01", "stated", "2027-04-30", "derived", "open")


@pytest.mark.parametrize(
    ("release", "opens", "closes", "expected"),
    [
        ("2026-01-01", "2026-03-01", "2026-04-30", "upcoming"),
        ("2026-04-01", "2026-03-01", "2026-04-30", "open"),
        ("2026-05-01", "2026-07-01", "2026-08-31", "upcoming"),
        ("2026-08-31", "2026-07-01", "2026-08-31", "open"),
        ("2026-12-01", "2026-07-01", "2026-08-31", "closed"),
    ],
)
@pytest.mark.parametrize("first", ["March 1", "March 1, 2026"])
def test_several_full_windows(release, opens, closes, expected, first):
    quotes = (
        (OPEN, f"{first} to April 30, 2026"),
        (OPEN, "July 1, 2026"),
        (CLOSE, "August 31, 2026"),
    )
    got = dates(release, "recurring_windows", *quotes)
    assert (got[0], got[2], got[4]) == (opens, closes, expected)


def test_several_openings_take_their_year_from_the_closings():
    quotes = (
        (OPEN, "March 1"),
        (OPEN, "July 1"),
        (CLOSE, "April 30, 2026"),
        (CLOSE, "August 31, 2026"),
    )
    got = dates("2026-05-15", None, *quotes)
    assert got == ("2026-07-01", "derived", "2026-08-31", "stated", "upcoming")


def test_windows_that_open_together_use_the_first_closing():
    quotes = [
        (OPEN, "July 1"),
        (CLOSE, "May 30, 2026"),
        (CLOSE, "April 30, 2026"),
    ]
    for order in (quotes, quotes[::-1]):
        assert dates("2026-04-01", None, *order)[2] == "2026-04-30"
        assert dates("2026-05-01", None, *order)[2] == "2026-05-30"


@pytest.mark.parametrize("release", ["2026-03-15", "2026-07-15"])
@pytest.mark.parametrize("intake", [None, "recurring_windows"])
@pytest.mark.parametrize(
    ("first", "second", "closing"),
    [
        ("March 1", "July 1", "August 31"),
        ("March 1, 2026", "July 1, 2026", "August 31, 2026"),
        ("March 1", "July 1", "August 31, 2026"),
        ("March 1, 2026", "July 1, 2026", "August 31"),
    ],
)
def test_two_openings_with_one_closing_are_unclear(
    release, intake, first, second, closing
):
    quotes = ((OPEN, first), (OPEN, second), (CLOSE, closing))
    assert dates(release, intake, *quotes) == UNKNOWN


def test_a_closing_missing_in_a_later_year_is_unclear():
    quotes = [(OPEN, "March 1"), (OPEN, "July 1")]
    ends = ("April 30, 2026", "August 31, 2026", "August 31, 2027")
    quotes += [(CLOSE, end) for end in ends]
    assert dates("2027-03-15", None, *quotes) == UNKNOWN


@pytest.mark.parametrize("closing", ["August 31", "August 31, 2026"])
def test_a_repeated_opening_is_one_opening(closing):
    quotes = ((OPEN, "July 1"), (OPEN, "July 1st"), (CLOSE, closing))
    got = dates("2026-07-15", "annual_cycle", *quotes)
    assert (got[0], got[2], got[4]) == ("2026-07-01", "2026-08-31", "open")


@pytest.mark.parametrize("year", ["", ", 2026"])
@pytest.mark.parametrize(
    ("release", "opens", "closes"),
    [
        ("2026-03-15", "2026-03-01", "2026-04-30"),
        ("2026-07-15", "2026-07-01", "2026-08-31"),
        ("2026-12-31", "2026-11-01", "2026-12-31"),
    ],
)
def test_three_complete_windows(release, opens, closes, year):
    quotes = [(OPEN, day) for day in ("March 1", "July 1", "November 1")]
    ends = ("April 30", "August 31", "December 31")
    quotes += [(CLOSE, end + year) for end in ends]
    got = dates(release, "recurring_windows", *quotes)
    assert (got[0], got[2], got[4]) == (opens, closes, "open")


def test_only_an_opening():
    one = (OPEN, "March 1, 2026")
    known = ("2026-03-01", "stated", None, "unknown")
    assert dates("2026-02-28", None, one) == (*known, "upcoming")
    assert dates("2026-03-01", None, one) == (*known, "open")


@pytest.mark.parametrize("release", ["2026-02-28", "2026-03-15", "2026-12-31"])
def test_only_a_yearly_opening_cannot_say_which_round_it_is(release):
    assert dates(release, "annual_cycle", (OPEN, "March 1")) == UNKNOWN


def test_only_a_closing():
    one = (CLOSE, "April 1, 2026")
    known = (None, "unknown", "2026-04-01", "stated")
    assert dates("2026-04-01", None, one) == (*known, "unknown")
    assert dates("2026-04-02", None, one) == (*known, "closed")
    yearly = dates("2026-04-02", "annual_cycle", (CLOSE, "April 1"))
    assert yearly == (None, "unknown", "2027-04-01", "derived", "unknown")


def test_rolling_with_a_stated_closing():
    one = (CLOSE, "April 1, 2026")
    assert dates("2026-04-01", "rolling", one)[4] == "open"
    assert dates("2026-04-02", "rolling", one)[4] == "closed"
    assert dates("2026-04-02", "rolling") == (*UNKNOWN[:4], "open")


@pytest.mark.parametrize("extra", [[], [(CLOSE, "April 1")]])
def test_past_date_on_a_yearly_program_is_not_projected(extra):
    got = dates("2026-12-31", "annual_cycle", (CLOSE, "April 1, 2026"), *extra)
    assert got == (None, "unknown", "2026-04-01", "stated", "closed")


def test_closing_before_opening_is_kept():
    quotes = ((OPEN, "May 1, 2026"), (CLOSE, "April 1, 2026"))
    for release in ("2026-01-01", "2026-04-15", "2026-12-31"):
        got = dates(release, None, *quotes)
        assert got[:4] == ("2026-05-01", "stated", "2026-04-01", "stated")


def test_february_29():
    window = ((OPEN, "February 1"), (CLOSE, "February 29"))
    leap = dates("2028-02-29", "annual_cycle", *window)
    assert leap == ("2028-02-01", "derived", "2028-02-29", "derived", "open")
    # 2027 has no such day: the closing is left blank, not moved.
    other = dates("2027-01-01", "annual_cycle", *window)
    assert other == ("2027-02-01", "derived", None, "unknown", "upcoming")
    stated = dates("2028-02-29", None, (CLOSE, "February 29, 2028"))
    assert stated[2:] == ("2028-02-29", "stated", "unknown")


def test_full_and_yearless_dates_that_differ_are_unclear():
    quotes = ((CLOSE, "April 30, 2026"), (CLOSE, "August 31"))
    assert dates("2026-01-01", "recurring_windows", *quotes) == UNKNOWN


def test_separate_quotes_that_share_a_day_are_unclear():
    quotes = [(OPEN, "March 1"), (OPEN, "July 1")]
    quotes += [(CLOSE, "July 1"), (CLOSE, "October 1")]
    assert dates("2026-08-01", "recurring_windows", *quotes) == UNKNOWN


# Ranges stay together


@pytest.mark.parametrize("year", ["", ", 2026"])
def test_back_to_back_ranges(year):
    quotes = (
        (OPEN, f"March 1{year} to July 1{year}"),
        (OPEN, f"July 1{year} to October 1{year}"),
    )
    got = dates("2026-08-01", "recurring_windows", *quotes)
    assert (got[0], got[2], got[4]) == ("2026-07-01", "2026-10-01", "open")


@pytest.mark.parametrize("release", ["2026-03-15", "2026-07-10", "2026-12-31"])
def test_reversed_range_is_kept_whatever_else_is_stated(release):
    quotes = (
        (OPEN, "March 1, 2026 to April 30, 2026"),
        (OPEN, "July 1, 2026 to June 30, 2026"),
    )
    got = dates(release, None, *quotes)
    assert got[:4] == ("2026-07-01", "stated", "2026-06-30", "stated")


def test_two_ranges_that_open_together():
    quotes = (
        (OPEN, "April 1, 2026 to April 30, 2026"),
        (OPEN, "April 1, 2026 to May 31, 2026"),
    )
    window = ("2026-04-01", "stated")
    assert dates("2026-04-30", None, *quotes)[2] == "2026-04-30"
    got = dates("2026-05-01", None, *quotes)
    assert got == (*window, "2026-05-31", "stated", "open")


@pytest.mark.parametrize("field", [OPEN, CLOSE])
def test_one_day_range(field):
    one = (field, "April 1, 2026 to April 1, 2026")
    window = ("2026-04-01", "stated", "2026-04-01", "stated")
    assert dates("2026-04-01", None, one) == (*window, "open")
    assert dates("2026-04-02", None, one) == (*window, "closed")


def test_range_takes_the_year_from_its_other_end():
    one = (OPEN, "November 1 to January 31, 2027")
    window = ("2026-11-01", "derived", "2027-01-31", "stated")
    assert dates("2026-12-31", None, one) == (*window, "open")
    two = (OPEN, "November 1, 2026 to January 31")
    window = ("2026-11-01", "stated", "2027-01-31", "derived")
    assert dates("2026-12-31", None, two) == (*window, "open")
    # 2027 has no February 29: that end stays blank.
    leap = (OPEN, "February 29 to March 31, 2027")
    assert dates("2027-03-01", None, leap)[:4] == (
        *(None, "unknown"),
        *("2027-03-31", "stated"),
    )


@pytest.mark.parametrize(
    "extra",
    [
        [(CLOSE, "March 1 to April 30, 2026")],  # filed under both fields
        [(OPEN, "March 1"), (CLOSE, "April 30")],  # its parts quoted again
        [(CLOSE, "April 30, 2026")],
        [(OPEN, "March 1 to April 30")],
    ],
)
def test_range_quoted_again_is_one_window(extra):
    quotes = [(OPEN, "March 1 to April 30, 2026"), *extra]
    for order in (quotes, quotes[::-1]):
        got = dates("2026-12-31", "annual_cycle", *order)
        assert got == ("2026-03-01", "derived", "2026-04-30", "stated", "closed")


def test_yearless_range_takes_the_year_of_a_full_date():
    quotes = ((OPEN, "March 1 to April 30"), (CLOSE, "April 30, 2026"))
    got = dates("2026-12-31", "annual_cycle", *quotes)
    assert got == ("2026-03-01", "derived", "2026-04-30", "stated", "closed")


@pytest.mark.parametrize("year", ["", ", 2026"])
def test_separate_opening_inside_a_range_is_unclear(year):
    quotes = ((OPEN, f"March 1{year} to August 31{year}"), (OPEN, f"July 1{year}"))
    assert dates("2026-07-15", "recurring_windows", *quotes) == UNKNOWN


def test_range_beside_a_separate_window():
    quotes = (
        (OPEN, "March 1 to April 30"),
        (OPEN, "July 1"),
        (CLOSE, "August 31"),
    )
    for release, opens in (("2026-04-01", "2026-03-01"), ("2026-08-01", "2026-07-01")):
        got = dates(release, "recurring_windows", *quotes)
        assert (got[0], got[4]) == (opens, "open")


def test_no_quote_is_unknown():
    assert dates("2026-01-01", None) == UNKNOWN
    assert dates("2026-01-01", "annual_cycle", (OPEN, "April")) == UNKNOWN


def test_quote_order_does_not_matter():
    quotes = [
        (OPEN, "March 1 to April 30"),
        (CLOSE, "August 31"),
        (OPEN, "July 1"),
        (OPEN, "March 1"),
    ]
    day = on("2026-01-01")
    for _ in range(400):
        forward = dates(str(day), "recurring_windows", *quotes)
        assert forward == dates(str(day), "recurring_windows", *quotes[::-1])
        assert forward[4] in ("open", "upcoming")
        day += timedelta(days=1)


# Status


def test_status_checks_closed_before_upcoming():
    inverted = on("2026-05-01"), on("2026-04-01")
    assert status(*inverted, None, on("2026-04-15")) == "closed"
    assert status(*inverted, "rolling", on("2026-04-01")) == "upcoming"
