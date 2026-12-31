"""The date rule: quotes in, dates and status out. All quotes are synthetic."""

from datetime import date, timedelta

import pytest

from cmprp.dates import grant_dates, read_quote, status

OPEN, CLOSE = "open_date", "close_date"


def on(text: str) -> date:
    return date.fromisoformat(text)


def dates(release: str, intake: str | None, *quotes: tuple[str, str]) -> tuple:
    """Opening, its basis, closing, its basis, status."""
    readings = [read_quote(field, text) for field, text in quotes]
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
        "Applications may be sent by 5:00 p.m. on April 1, 2026.",
        "April 1, 2026 - 5:00 p.m.",
        "Round 1 April 1, 2026",
        "Round 1 - April 1, 2026",
        "FY 2027 applications are due April 1, 2026",
        "Due April 1, 2026. The April 1 deadline is final.",
        "Applications received after April 1, 2026 are not reviewed",
        "on or before April 1, 2026",
        "The deadline was extended to April 1, 2026",
    ],
)
def test_accepted_full_dates(text):
    assert read_quote(CLOSE, text) == [(CLOSE, (2026, 4, 1), "stated")]


@pytest.mark.parametrize("text", ["April 1", "Apr. 1st", "1 April", "April 1, 5:00 pm"])
def test_month_and_day_without_a_year(text):
    assert read_quote(OPEN, text) == [(OPEN, (None, 4, 1), "stated")]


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
    assert read_quote(OPEN, text) == [(OPEN, (None, month, 5), "stated")]


@pytest.mark.parametrize(
    ("text", "first", "second", "bases"),
    [
        ("March 1 to April 30", (None, 3, 1), (None, 4, 30), "ss"),
        ("March 1, 2026 – April 30, 2026", (2026, 3, 1), (2026, 4, 30), "ss"),
        ("3/1/2026-4/30/2026", (2026, 3, 1), (2026, 4, 30), "ss"),
        ("March 1 through April 30, 2026", (2026, 3, 1), (2026, 4, 30), "ds"),
        ("November 1 to January 31, 2027", (2026, 11, 1), (2027, 1, 31), "ds"),
        ("November 1, 2026 to January 31", (2026, 11, 1), (2027, 1, 31), "sd"),
        ("Monday, March 1 to Friday, April 30", (None, 3, 1), (None, 4, 30), "ss"),
    ],
)
@pytest.mark.parametrize("field", [OPEN, CLOSE])
def test_range_gives_both_ends(field, text, first, second, bases):
    names = {"s": "stated", "d": "derived"}
    assert read_quote(field, text) == [
        (OPEN, first, names[bases[0]]),
        (CLOSE, second, names[bases[1]]),
    ]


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
        "February 29 to March 31, 2027",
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
        "2026 deadline: April 1",
        "Opens in March and closes April 30, 2026",
        "June 1 through August 2026",
        "The deadline moved from April 1, 2026 to May 1, 2026",
    ],
)
@pytest.mark.parametrize("field", [OPEN, CLOSE])
def test_quotes_that_are_not_used(field, text):
    assert read_quote(field, text) == []


def test_strictly_before_or_after_is_not_the_boundary_day():
    assert read_quote(CLOSE, "must arrive before April 1, 2026") == []
    assert read_quote(CLOSE, "must arrive prior to April 1, 2026") == []
    assert read_quote(OPEN, "accepted after April 1, 2026") == []
    assert read_quote(OPEN, "accepted on or after April 1, 2026")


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


def test_windows_that_share_a_day_are_unclear():
    quotes = ((OPEN, "March 1 to July 1"), (OPEN, "July 1 to October 1"))
    assert dates("2026-08-01", "recurring_windows", *quotes) == UNKNOWN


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
