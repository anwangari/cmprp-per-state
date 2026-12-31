"""The date rule: turn verified quotes into dates and a status.

Plain functions: no I/O, and the release date is always passed in.
A quote or a set of windows that can be read two ways gives no date.
"""

import re
from collections.abc import Iterable
from datetime import date
from typing import NamedTuple

OPEN, CLOSE = "open_date", "close_date"
DATE_FIELDS = (OPEN, CLOSE)
YEARLY = ("annual_cycle", "recurring_windows")


class Day(NamedTuple):
    """A date as written: the year may be missing."""

    year: int | None
    month: int
    day: int


Reading = list[tuple[str, Day, str]]  # field, day, basis
Window = tuple[Day | None, Day | None]


# Reading a quote

_MONTHS = [
    *("jan", "feb", "mar", "apr", "may", "jun"),
    *("jul", "aug", "sep", "oct", "nov", "dec"),
]
# The capital keeps "you may 1" from being a date.
_MONTH = (
    r"(?<![A-Za-z])(?=[A-Z])(?i:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?"
    r"|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?"
    r"|dec(?:ember)?)(?![A-Za-z])\.?"
)
_DAY = r"\d{1,2}(?:st|nd|rd|th)?(?!\w)"
_YEAR = r"(?:(?:,\s*|\s+)(20\d\d)(?!\w))?"
_DATE = re.compile(
    r"(?<![\d-])(20\d\d)-(\d\d)-(\d\d)(?![\d-])"
    r"|(?<![\d/])(\d{1,2})/(\d{1,2})/(20\d\d)(?![\d/])"
    rf"|({_MONTH})\s+({_DAY}){_YEAR}"
    # "Round 1 April 30" is April 30, and "5:30 April 2026" has no day.
    rf"|(?<![\d:/.,$–-])({_DAY})\s+({_MONTH})(?!\s+{_DAY}){_YEAR}"
)
_ORDERS = ("ymd", "mdy", "mdy", "dmy")  # one per alternative above

_WEEKDAY = r"(?:[A-Z][a-z]+day,?\s+)?"
_RANGE = re.compile(rf",?\s*(?:to|through|thru|until|-|–|—)\s*{_WEEKDAY}")
_MOVED = re.compile(r"(?i)extend|moved|chang|postpone|reschedul|delay")
_OFFSET = re.compile(
    r"(?i)\b(?:days?|weeks?|months?)\s+(?:before|after|from|prior|of)\b"
)
# "Before April 1" does not close on April 1. "On or before April 1" does.
_STRICT = {
    OPEN: re.compile(rf"(?<!on or )(?i:after)\s+{_WEEKDAY}$"),
    CLOSE: re.compile(rf"(?<!on or )(?i:before|prior to)\s+{_WEEKDAY}$"),
}
# Two days sharing one month: "April 1-30", "1 to 30 April".
_JOIN = r"\s*(?:,|-|–|—|&|to|through|thru|and|or)\s*"
_SHARED_MONTH = re.compile(
    rf"{_MONTH}\s+{_DAY}{_JOIN}\d{{1,2}}(?![\d:/]|\s*[ap]\.?m)"
    rf"|(?<!\d)\d{{1,2}}{_JOIN}{_DAY}\s+{_MONTH}(?!\s+{_DAY})"
)
# Date-like text left once the dates are taken out: "4/1", "4/1/26", "August".
_LEFTOVER = re.compile(rf"\d{{1,2}}/\d{{1,2}}|\d{{1,2}}-\d{{1,2}}-\d\d|{_MONTH}")
_LEFTOVER_YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")


def _day(match: re.Match) -> Day:
    groups = match.groups()
    start = next(i for i in range(0, 12, 3) if groups[i + 1])
    parts = dict(zip(_ORDERS[start // 3], groups[start : start + 3], strict=True))
    name = parts["m"][:3].lower()
    month = _MONTHS.index(name) + 1 if name in _MONTHS else int(parts["m"])
    year = int(parts["y"]) if parts["y"] else None
    return Day(year, month, int(re.match(r"\d+", parts["d"])[0]))


def _to_date(day: Day | None) -> date | None:
    """The calendar date, or None for a day that does not exist."""
    try:
        return date(*day) if day else None
    except ValueError:
        return None


def _exists(day: Day) -> bool:
    # Without a year, February 29 is possible: 2000 was a leap year.
    return _to_date(day._replace(year=day.year or 2000)) is not None


def _drop_repeats(days: Iterable[Day]) -> set[Day]:
    """Drop "April 1" when "April 1, 2026" is there too."""
    days = set(days)
    full = {day[1:] for day in days if day.year}
    return {day for day in days if day.year or day[1:] not in full}


def _on_or_before(day: Day, end: Day) -> Day:
    same = day._replace(year=end.year)
    return same if same <= end else day._replace(year=end.year - 1)


def _on_or_after(day: Day, start: Day) -> Day:
    same = day._replace(year=start.year)
    return same if same >= start else day._replace(year=start.year + 1)


def _read_range(first: Day, second: Day) -> Reading:
    bases = ["stated", "stated"]
    if second.year and not first.year:
        first, bases[0] = _on_or_before(first, second), "derived"
    elif first.year and not second.year:
        second, bases[1] = _on_or_after(second, first), "derived"
    if not (_exists(first) and _exists(second)):
        return []
    return [(OPEN, first, bases[0]), (CLOSE, second, bases[1])]


def read_quote(field: str, quote: str) -> Reading:
    """The one date, or the two ends of the one range, that a quote states."""
    matches = list(_DATE.finditer(quote))
    days = [_day(match) for match in matches]
    if not days or not all(_exists(day) for day in days):
        return []
    rest = _DATE.sub(" ", quote)
    if (
        _SHARED_MONTH.search(quote)
        or _OFFSET.search(quote)
        or _LEFTOVER.search(rest)
        or (_LEFTOVER_YEAR.search(rest) and not any(day.year for day in days))
        or _STRICT[field].search(quote[: matches[0].start()])
    ):
        return []
    distinct = _drop_repeats(days)
    if len(distinct) == 1:
        return [(field, distinct.pop(), "stated")]
    if len(days) == 2 and not _MOVED.search(quote):
        between = quote[matches[0].end() : matches[1].start()]
        if _RANGE.fullmatch(between):
            return _read_range(*days)
    return []


# Choosing the dates


def _pair(openings: set[Day], closings: set[Day]) -> list[Window]:
    """Pair each opening with the first closing on or after it."""
    if openings and closings and max(closings) < min(openings):
        # Contradictory: kept as stated, so the quality gate stops the release.
        return [(min(openings), max(closings))]
    windows: list[Window] = [
        (start, min((end for end in closings if end >= start), default=None))
        for start in openings
    ]
    paired = {end for _, end in windows}
    return windows + [(None, end) for end in closings - paired]


def _borrow_openings(openings: set[Day], closings: set[Day]) -> list[Window]:
    """Give yearless openings the year of the full closings they lead to."""
    first = min(closings)
    windows: list[Window] = []
    for end in closings:
        starts = {_on_or_before(day, end) for day in openings}
        for start in starts:
            # Before the first closing, an earlier round may have closed unseen.
            also_leads_here = start > first and not any(
                start <= other < end for other in closings
            )
            if start == max(starts) or also_leads_here:
                windows.append((start, end))
    used = {start[1:] for start, _ in windows}
    return windows if len(used) == len(openings) else []


def _windows(
    openings: set[Day], closings: set[Day], intake_type: str | None, release: date
) -> list[Window]:
    """Every window the quotes support, with a year on each day."""
    dated = [{bool(day.year) for day in side} for side in (openings, closings)]
    shared = {day[1:] for day in openings} & {day[1:] for day in closings}
    if max(map(len, dated)) > 1 or (shared and len(openings) > 1):
        return []  # unclear
    if dated == [{False}, {True}]:
        windows = _borrow_openings(openings, closings)
    elif dated == [{True}, {False}]:
        windows = [(o, min(_on_or_after(end, o) for end in closings)) for o in openings]
    elif False not in dated[0] | dated[1]:
        windows = _pair(openings, closings)
    else:
        # A yearly opening alone cannot tell this round from the next.
        if intake_type not in YEARLY or not closings:
            return []
        years = range(release.year - 1, release.year + 3)
        openings = {day._replace(year=y) for day in openings for y in years}
        closings = {day._replace(year=y) for day in closings for y in years}
        windows = _pair(openings, closings)
    # Two openings with one closing: the page's other closing was missed.
    ends = [end for start, end in windows if start and end]
    return windows if len(ends) == len(set(ends)) else []


def _choose(windows: list[Window], release: date) -> Window:
    """The window that contains the release date, else the next, else the last."""
    today = Day(release.year, release.month, release.day)
    # Among windows that opened together, the first to close wins.
    windows = sorted(windows, key=lambda window: (window[1] is None, window[1]))
    current = [
        (start, end)
        for start, end in windows
        if start and start <= today and (end is None or end >= today)
    ]
    if current:
        return max(current, key=lambda window: window[0])
    ahead = [window for window in windows if (window[0] or window[1]) >= today]
    if ahead:
        return min(ahead, key=lambda window: window[0] or window[1])
    return max(windows, key=lambda window: window[1], default=(None, None))


def status(
    open_date: date | None,
    close_date: date | None,
    intake_type: str | None,
    release: date,
) -> str:
    """The dictionary's status rule, in its order."""
    if close_date and close_date < release:
        return "closed"
    if open_date and open_date > release:
        return "upcoming"
    if open_date or intake_type == "rolling":
        return "open"
    return "unknown"


def grant_dates(
    readings: Iterable[Reading], intake_type: str | None, release: date
) -> dict[str, date | str | None]:
    """The two dates, their bases and the status of one grant."""
    found: dict[str, dict[Day, str]] = {OPEN: {}, CLOSE: {}}
    for field, day, basis in (item for reading in readings for item in reading):
        if found[field].get(day) != "stated":
            found[field][day] = basis
    sides = [_drop_repeats(found[field]) for field in DATE_FIELDS]
    window = _choose(_windows(*sides, intake_type, release), release)
    dates = {f: _to_date(day) for f, day in zip(DATE_FIELDS, window, strict=True)}
    bases = {
        f"{field}_basis": found[field].get(day, "derived")
        if dates[field]
        else "unknown"
        for field, day in zip(DATE_FIELDS, window, strict=True)
    }
    return dates | bases | {"status": status(*dates.values(), intake_type, release)}
