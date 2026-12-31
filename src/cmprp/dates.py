"""The date rule: turn verified quotes into dates and a status.

Plain functions: no I/O, and the release date is always passed in.
A quote or a set of windows that can be read two ways gives no date.
"""

import re
from collections.abc import Iterable
from datetime import date
from typing import NamedTuple

DATE_FIELDS = OPEN, CLOSE = "open_date", "close_date"
YEARLY = ("annual_cycle", "recurring_windows")


class Day(NamedTuple):
    """A date as written: the year may be missing."""

    year: int | None
    month: int
    day: int


# An opening and a closing. A range quote gives both, any other quote one.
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

# What may stand between a cue and its date.
_TIME = (
    r"(?>(?:12(?::00)?\s+)?noon\b|\d{1,2}(?::\d\d)?\s*[ap]\.?\s?m\b\.?|\d{1,2}:\d\d"
    r"|(?:close of business|end of day|cob)\b)"
    r"(?:\s*\(?(?:[ecmp][sd]?t|(?:eastern|central|mountain|pacific)"
    r"(?:\s+(?:standard|daylight))?(?:\s+time)?)\b\)?)?"
)
_WEEKDAY = r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b"
_FILL = rf"(?:[\s,:()–—-]|\b(?:date|is|are|of|on|at)\b|{_TIME}|{_WEEKDAY})*"

_OPENING = (
    r"(?:re)?open(?:s|ed|ing)?|begin(?:s|ning)?|began|start(?:s|ed|ing)?"
    r"|on or after|not? earlier than|available|accepted"
    r"|(?:open|available|accepted|submitted) from"
)
_CLOSING = (
    r"due|deadline|deadline for (?:submitting )?(?:applications?|proposals?)"
    r"|deadline to (?:apply|submit)|by|not? later than|on or before"
    r"|clos(?:es?|ed|ing)|end(?:s|ed|ing)?|through|thru|until"
)
_RANGE_CUE = (
    rf"{_OPENING}|from|accept(?:s|ing)?|applications?|(?:application|submission) period"
    r"|(?:window|cycle|round)(?: \d+)?"
)
_CUES = {
    name: re.compile(rf"(?i)\b(?:{words})(?!\w){_FILL}$")
    for name, words in ((OPEN, _OPENING), (CLOSE, _CLOSING), ("range", _RANGE_CUE))
}
_ONLY_FILL = re.compile(rf"(?i){_FILL}\.?\s*")
_BETWEEN = re.compile(rf"(?i){_FILL}(?:\b(?:to|through|thru|until)\b|[-–—]){_FILL}")

# Refused wherever it stands in the quote.
_REFUSED = re.compile(
    r"(?i)\b(?:extend|moved|chang|postpon|reschedul|delay|cancel|suspend|withdr|waiv"
    r"|tentativ|estimat|anticipat|expect)"
    # Midnight can mean either end of the day.
    r"|\bmidnight|\b12(?::00)?\s*a\.?\s?m\b|\b0?0:00"
    # A date without its year in full: "4/1", "4/1/26", "4-1-26".
    r"|(?<![\d/-])\d{1,2}(?:/\d{1,2}|-\d{1,2}-\d\d)"
    # An alternative or a condition.
    r"|(?<!\bon )\bor\b|\bor\b(?! (?:before|after)\b)"
    r"|\b(?:whichever|unless|except|if|subject to|depending|no longer)\b"
    r"|\b(?:until|while) (?:the )?fund"
)
# After the first date, once dates, times and weekdays are out: a second
# deadline, a period or a repeat, as in "and 15", "in October", "for two weeks".
_AFTER = re.compile(
    rf"\d|{_MONTH}|(?i:\b(?:days?|weeks?|months?|monthly|quarter(?:ly)?|thereafter)\b)"
)
_CLOCK = re.compile(rf"(?i){_TIME}|{_WEEKDAY}")
_NOT = re.compile(r"(?i)\b(?:not(?! (?:later|earlier) than)|cannot)\b")
_OTHER_YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)|FY\s*'?\d\d")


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


def read_quote(field: str, quote: str) -> Window | None:
    """The one date or range a quote states, as written. None when unclear.

    A date counts when a cue for its field stands directly before it, or when
    the quote holds nothing else.
    """
    quote = " ".join(quote.split())
    matches = list(_DATE.finditer(quote))
    days = [_day(match) for match in matches]
    if not days or not all(_exists(day) for day in days):
        return None
    after = _CLOCK.sub(" ", _DATE.sub(" ", quote[matches[0].end() :]))
    if (
        _AFTER.search(after)
        or _REFUSED.search(_DATE.sub(" ", quote))
        or _NOT.search(quote[: matches[0].start()])
        or (_OTHER_YEAR.search(quote) and not any(day.year for day in days))
    ):
        return None
    before = [quote[: match.start()] for match in matches]
    alone = _ONLY_FILL.fullmatch(before[0]) and _ONLY_FILL.fullmatch(
        quote[matches[-1].end() :]
    )
    if len(days) == 2 and _BETWEEN.fullmatch(
        quote[matches[0].end() : matches[1].start()]
    ):
        return tuple(days) if alone or _CUES["range"].search(before[0]) else None
    distinct = _drop_repeats(days)
    if len(distinct) > 1:
        return None
    if not alone and not any(_CUES[field].search(text) for text in before):
        return None
    return (distinct.pop(), None) if field == OPEN else (None, distinct.pop())


# Choosing the dates


def _on_or_before(day: Day, end: Day) -> Day:
    same = day._replace(year=end.year)
    return same if same <= end else day._replace(year=end.year - 1)


def _on_or_after(day: Day, start: Day) -> Day:
    same = day._replace(year=start.year)
    return same if same >= start else day._replace(year=start.year + 1)


def _add_year(span: Window, stated: list[set[Day]]) -> list[Window]:
    """Give a range the year of its other end, or of the same day stated in full."""
    start, end = span
    if start.year and end.year:
        return [span]
    starts, ends = (
        [day] if day.year else [full for full in side if full[1:] == day[1:]]
        for day, side in zip(span, stated, strict=True)
    )
    if ends and not start.year:
        return [(_on_or_before(start, full), full) for full in ends]
    return [(full, _on_or_after(end, full)) for full in starts] or [span]


def _separate(days: Iterable[Day], range_ends: set[Day]) -> set[Day]:
    """Days from single-date quotes that do not repeat the end of a range."""
    repeated = range_ends | {end._replace(year=None) for end in range_ends}
    return _drop_repeats(days) - repeated


def _pair(openings: set[Day], closings: set[Day], ranges: set[Window]) -> list[Window]:
    """Pair each separate opening with the first closing on or after it."""
    if openings and closings and not ranges and max(closings) < min(openings):
        # Contradictory: kept as stated, so the quality gate stops the release.
        return [(min(openings), max(closings))]
    ends = closings | {end for _, end in ranges}
    windows: list[Window] = [
        (start, min((end for end in ends if end >= start), default=None))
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
    ranges: set[Window],
    openings: set[Day],
    closings: set[Day],
    intake_type: str | None,
    release: date,
) -> list[Window]:
    """Every window the quotes support, with a year on each day."""
    reversed_ranges = [(o, end) for o, end in ranges if o.year and end < o]
    if reversed_ranges:
        return [min(reversed_ranges)]  # as stated, for the quality gate
    sides = openings | {o for o, _ in ranges}, closings | {end for _, end in ranges}
    dated = [{bool(day.year) for day in side} for side in sides]
    shared = {day[1:] for day in openings} & {day[1:] for day in closings}
    if max(map(len, dated)) > 1 or (shared and len(openings) > 1):
        return []  # unclear
    if dated == [{False}, {True}]:
        windows = _borrow_openings(openings, closings)
    elif dated == [{True}, {False}]:
        windows = [(o, min(_on_or_after(end, o) for end in closings)) for o in openings]
    elif False not in dated[0] | dated[1]:
        windows = _pair(openings, closings, ranges)
    else:
        # A yearly opening alone cannot tell this round from the next.
        if intake_type not in YEARLY or not sides[1]:
            return []
        years = range(release.year - 1, release.year + 3)
        openings = {day._replace(year=y) for day in openings for y in years}
        closings = {day._replace(year=y) for day in closings for y in years}
        starts = [(o._replace(year=y), end) for o, end in ranges for y in years]
        ranges = {(start, _on_or_after(end, start)) for start, end in starts}
        windows = _pair(openings, closings, ranges)
    # Two openings with one closing: the page's other closing was missed.
    ends = [end for start, end in windows if start and end]
    ends += {end for _, end in ranges}
    return [*windows, *ranges] if len(ends) == len(set(ends)) else []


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
    readings: list[Window], intake_type: str | None, release: date
) -> dict[str, date | str | None]:
    """The two dates, their bases and the status of one grant."""
    stated = [{day for day in side if day and day.year} for side in zip(*readings)]
    stated = stated or [set(), set()]
    ranges = {w for r in readings if all(r) for w in _add_year(r, stated)}
    single = [reading for reading in readings if not all(reading)]
    openings, closings = (
        _separate((r[i] for r in single if r[i]), {w[i] for w in ranges})
        for i in (0, 1)
    )
    windows = _windows(ranges, openings, closings, intake_type, release)
    window = _choose(windows, release)
    dates = [_to_date(day) for day in window]
    bases = [
        "unknown" if value is None else "stated" if day in full else "derived"
        for value, day, full in zip(dates, window, stated, strict=True)
    ]
    return {
        **dict(zip(DATE_FIELDS, dates, strict=True)),
        **{f"{f}_basis": basis for f, basis in zip(DATE_FIELDS, bases, strict=True)},
        "status": status(*dates, intake_type, release),
    }
