"""Gate stage: may a built release be published? Changes no file.

What a check cannot decide is a problem. Problems never repeat a value of the data.
"""

import csv
import io
import json
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from pathlib import Path
from typing import Any, NamedTuple

import duckdb

from .build import CONTACTS, BuildError, load_state_file, read_release, write_table
from .changes import Change, Tables, find_changes, to_csv, to_feed
from .dates import DATE_FIELDS, read_quote, status
from .eval import DEFAULT_FIXTURES, SCORER_VERSION, SELECTED, baseline_doc, load_json
from .evidence import AMOUNTS, CONTACT, Page, amounts, contact_loss, fits_method
from .fetch_all import Store, StoreError
from .people import Offices
from .registry import STATE_NAMES
from .schema import KEYS, Column, load_columns

MAX_AGE_DAYS = 7
CHANGE_FILES = ("changes.csv", "feed.xml")
CAPS = ("cap_per_facility_per_year", "multi_year_max")

# Every other column must have a value.
OPTIONAL = {
    "opportunities": {
        *("administering_agency", "eligible_applicants", "intake_type"),
        *(*DATE_FIELDS, *AMOUNTS, "funding_basis", "funding_source"),
        *("application_method", CONTACT),
        "review_status",  # "auto_passed" can only be set once this gate has passed
    },
    "requirements": {"opportunity_id"},
    "states": {
        *("program_page_url", "agency", *CONTACTS, "contact_source_url"),
        *("contact_verified", "last_checked"),
    },
    "federal_caps": {*CAPS, "max_duration_months"},
    "evidence": {"opportunity_id"},
}

# How `people` reads each text column that has no fixed list. A text column that is
# not here blocks every release.
TEXT_COLUMNS = {
    "opportunities": {
        "opportunity_id": "id",
        "state_abb": "state",
        "state_name": "state_name",
        "title": "text",
        "administering_agency": "agency",
        "application_contact": "application_contact",
        "source_url": "url",
        "extracted_by": "model",
    },
    "requirements": {
        "requirement_id": "id",
        "opportunity_id": "id",
        "state_abb": "state",
        "requirement": "text",
        "evidence_quote": "text",
        "source_url": "url",
    },
    "states": {
        "state_abb": "state",
        "state_name": "state_name",
        "program_page_url": "url",
        "agency": "agency",
        **dict.fromkeys(CONTACTS, "contact"),
        "contact_source_url": "url",
    },
    "federal_caps": {"category": "text", "source_url": "url"},
    "evidence": {
        "opportunity_id": "id",
        "field": "field",
        "quote": "quote",
        "source_url": "url",
    },
}
_ID = re.compile(r"[0-9a-f]{16}")
_MODEL = re.compile(r"[A-Za-z0-9._:-]+(?:/[A-Za-z0-9._:-]+)+")


class GateError(Exception):
    """The gate could not run. Names the kind of problem and the file."""

    def __init__(self, kind: str, file: str) -> None:
        super().__init__(f"{kind}: {file}")
        self.kind, self.file = kind, file


class Problem(NamedTuple):
    reason: str
    table: str | None = None
    state: str | None = None
    id: str | None = None
    column: str | None = None


@dataclass
class Release:
    """Everything the checks read."""

    day: date
    schema: dict[str, dict[str, Column]]  # the dictionary's
    names: set[str]  # of the files in the folder
    columns: dict[str, list[tuple[str, str]]]
    tables: dict[str, list[dict[str, Any]]]
    files: dict[str, bytes]
    as_csv: dict[str, bytes | None]  # each Parquet table as the build writes it
    inputs: dict[str, dict]
    old: Tables | None
    old_inputs: dict[str, dict]
    pages: dict[str, list[Page]]
    stored_urls: dict[str, set[str]]
    report: Any
    fixtures: Path

    @cached_property
    def grants(self) -> dict[str, dict]:
        return {row["opportunity_id"]: row for row in self.tables["opportunities"]}

    @cached_property
    def quotes(self) -> dict[tuple[str | None, str], list[str]]:
        """The verified quotes by grant and field."""
        found = defaultdict(list)
        for row in self.tables["evidence"]:
            if row["quote_verified"] is True:
                found[row["opportunity_id"], row["field"]].append(row["quote"])
        return found

    @cached_property
    def new(self) -> Tables:
        rules = {row["requirement_id"]: row for row in self.tables["requirements"]}
        names = {row["state_abb"]: row["state_name"] for row in self.tables["states"]}
        return Tables(self.grants, rules, names)

    @cached_property
    def changes(self) -> list[Change]:
        return find_changes(self.old, self.new, self.day)

    @cached_property
    def feed(self) -> str:
        return to_feed(self.old, self.new, self.changes, self.day)

    @cached_property
    def offices(self) -> dict[str, Offices]:
        """As at extraction: from the pages of the state that ever loaded."""
        return {
            state: Offices([page.url for page in pages], [page.text for page in pages])
            for state, pages in self.pages.items()
        }

    @cached_property
    def urls(self) -> dict[str, set[str]]:
        """The registered pages of each state. A state that kept old data, or an old
        value in `changes.csv`, can name one that is no longer registered."""
        found = defaultdict(set)
        for state, urls in self.stored_urls.items():
            found[state] |= urls
        for records in (self.inputs, self.old_inputs):
            for state, record in records.items():
                found[state] |= {record.get("program_page_url")} - {None}
                found[state] |= (record.get("extracted_from") or {"pages": {}})[
                    "pages"
                ].keys()
        return found


# Reading


def _read_tables(folder: Path, schema: dict) -> tuple[dict, dict, dict]:
    """Columns and rows of each Parquet file, and its rows as the build's CSV."""
    columns, tables, as_csv = {}, {}, {}
    config = {"threads": 1}  # as the build
    with tempfile.TemporaryDirectory() as tmp:
        for table in KEYS:
            name = f"{table}.parquet"
            try:
                # DuckDB would read [ and * in the user's own path as a pattern.
                copy = shutil.copyfile(folder / name, Path(tmp, name))
                with duckdb.connect(":memory:", config=config) as conn:
                    conn.read_parquet(str(copy)).create_view(table)
                    found = conn.table(table)
                    columns[table] = [
                        tuple(row[:2])
                        for row in conn.execute(f"DESCRIBE {table}").fetchall()
                    ]
                    tables[table] = [
                        dict(zip(found.columns, row, strict=True))
                        for row in found.fetchall()
                    ]
                    as_csv[table] = None
                    if columns[table] == _expected(schema[table]):
                        path = Path(tmp, f"{table}.csv")
                        write_table(conn, table, path)
                        as_csv[table] = path.read_bytes()
            except (OSError, duckdb.Error):
                raise GateError("unreadable", name) from None
    return columns, tables, as_csv


def _expected(columns: dict) -> list[tuple[str, str]]:
    return [(name, column.kind) for name, column in columns.items()]


def _read_inputs(folder: Path) -> dict[str, dict]:
    try:
        records = {p.stem: load_state_file(p) for p in sorted(folder.glob("*.json"))}
    except BuildError as exc:
        raise GateError("invalid_state_file", exc.file) from None
    if not records:
        raise GateError("no_state_file", folder.name)
    return records


def _read_store(folder: Path) -> tuple[dict[str, list[Page]], dict[str, set[str]]]:
    """The last good page texts and all page URLs, by state."""
    pages, urls = defaultdict(list), defaultdict(set)
    try:
        # Opening a store writes to it, so open a copy.
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copyfile(folder / "fetch.json", Path(tmp, "fetch.json"))
            shutil.copytree(folder / "pages", Path(tmp, "pages"))
            store = Store(Path(tmp))
            for (state, url), record in store.records.items():
                urls[state].add(url)
                if record.last_ok:
                    text = store.path(state, url).read_bytes().decode("utf-8")
                    pages[state].append(Page(url, text))
    except (OSError, StoreError, UnicodeDecodeError):
        raise GateError("unreadable", "fetch.json") from None
    return dict(pages), dict(urls)


def load(
    release: Path,
    inputs: Path,
    store: Path,
    report: Path,
    day: date,
    previous: Path | None = None,
    previous_inputs: Path | None = None,
) -> Release:
    """Read every file. Raises GateError when one is missing or damaged."""
    if (previous is None) != (previous_inputs is None):
        raise GateError("incomplete_previous", "previous")
    schema = load_columns()
    columns, tables, as_csv = _read_tables(release, schema)
    names = [*CHANGE_FILES, *(f"{table}.csv" for table in KEYS)]
    files = {}
    for name in names:
        try:
            files[name] = (release / name).read_bytes()
        except OSError:
            raise GateError("unreadable", name) from None
    try:
        old = read_release(previous) if previous else None
    except BuildError as exc:
        raise GateError(exc.kind, exc.file) from None
    try:
        scores = load_json(report)
    except (OSError, ValueError, RecursionError):
        raise GateError("unreadable", report.name) from None
    pages, urls = _read_store(store)
    return Release(
        day=day,
        schema=schema,
        names={path.name for path in release.iterdir()},
        columns=columns,
        tables=tables,
        files=files,
        as_csv=as_csv,
        inputs=_read_inputs(inputs),
        old=old,
        old_inputs=_read_inputs(previous_inputs) if previous_inputs else {},
        pages=pages,
        stored_urls=urls,
        report=scores,
        fixtures=DEFAULT_FIXTURES,
    )


# Naming the place of a problem


def _known_state(value: Any) -> str | None:
    return value if value in STATE_NAMES or value == "US" else None


def _known_id(value: Any) -> str | None:
    return value if isinstance(value, str) and _ID.fullmatch(value) else None


def _at(reason: str, table: str, row: dict, column: str | None = None) -> Problem:
    """The state and ID are named only when they are ones, not some other text."""
    key = KEYS[table] if table in ("opportunities", "requirements") else None
    row_id = _known_id(row.get(key or "opportunity_id"))
    return Problem(reason, table, _known_state(row.get("state_abb")), row_id, column)


# Checks


def _coverage(r: Release) -> Iterator[Problem]:
    found = Counter(row["state_abb"] for row in r.tables["states"])
    for state in STATE_NAMES:
        if found[state] != 1:
            yield Problem("repeated" if found[state] else "missing", "states", state)
    if found.keys() - STATE_NAMES.keys():
        yield Problem("unknown_state", "states", column="state_abb")


def _value_problem(value: Any, column: Column, optional: bool) -> str | None:
    if value is None:
        return None if optional else "missing"
    if value == [] or isinstance(value, str) and not value.strip():
        return "blank"
    if column.values:
        items = value if isinstance(value, list) else [value]
        return None if set(items) <= set(column.values) else "not_in_list"
    # An infinite date reads as the year 1 or 9999, one before the year 1 as text.
    if column.kind == "DATE" and not (
        isinstance(value, date) and 2000 <= value.year < 2100
    ):
        return "impossible_date"
    return None


def _schema(r: Release) -> Iterator[Problem]:
    expected_files = {*CHANGE_FILES}
    for table, columns in r.schema.items():
        expected_files |= {f"{table}.csv", f"{table}.parquet"}
        found = r.columns[table]
        if found != _expected(columns):
            wrong = [pair[0] for pair in _expected(columns) if pair not in found]
            yield from (Problem("wrong_column", table, column=name) for name in wrong)
            if not wrong:
                yield Problem("unknown_column_or_order", table)
            continue
        rows = r.tables[table]
        if not rows and table != "federal_caps":  # `amounts` reports that one
            yield Problem("empty_table", table)
        for row in rows:
            for name, column in columns.items():
                optional = name in OPTIONAL[table]
                if reason := _value_problem(row[name], column, optional):
                    yield _at(reason, table, row, name)
        if key := KEYS[table]:
            for value, count in Counter(row[key] for row in rows).items():
                if count > 1:
                    yield _at("repeated_id", table, {key: value}, key)
        if r.files[f"{table}.csv"] != r.as_csv[table]:
            yield Problem("csv_differs", table)
    if r.names != expected_files:
        yield Problem("unexpected_file")
    yield from _links(r)
    if r.files["changes.csv"] != to_csv(r.changes).encode():
        yield Problem("differs_from_tables", "changes.csv")
    if r.files["feed.xml"] != r.feed.encode():
        yield Problem("differs_from_tables", "feed.xml")


def _links(r: Release) -> Iterator[Problem]:
    """Values that must agree with another column or table."""
    for table in ("requirements", "evidence"):
        for row in r.tables[table]:
            owner = row["opportunity_id"]
            if owner is not None and owner not in r.grants:
                yield _at("no_such_grant", table, row, "opportunity_id")
    for row in r.tables["requirements"]:
        grant = r.grants.get(row["opportunity_id"])
        if grant and grant["state_abb"] != row["state_abb"]:
            yield _at("grant_of_other_state", "requirements", row, "opportunity_id")
        if (row["scope"] == "federal") != (row["state_abb"] == "US"):
            yield _at("wrong_scope", "requirements", row, "scope")
    for row in r.tables["states"]:
        if any(row[field] is not None for field in CONTACTS):
            for column in ("contact_source_url", "contact_verified"):
                if row[column] is None:
                    yield _at("missing", "states", row, column)


def _states_date(r: Release, grant: dict, side: int) -> bool:
    """A range is stored under one date field and states both, so every date quote is
    read again as the build reads it."""
    value = grant[DATE_FIELDS[side]]
    readings = (
        read_quote(field, quote)
        for field in DATE_FIELDS
        for quote in r.quotes[grant["opportunity_id"], field]
    )
    wanted = (value.year, value.month, value.day)
    return any(reading and reading[side] == wanted for reading in readings)


def _states_amount(r: Release, grant: dict, field: str) -> bool:
    value, quotes = grant[field], r.quotes[grant["opportunity_id"], field]
    if field == "funding_min" and value == 0:  # may rest on the cap alone
        return bool(quotes)
    return any(value in amounts(quote) for quote in quotes)


def _evidence(r: Release) -> Iterator[Problem]:
    for table, column in (("requirements", "evidence_quote"), ("evidence", "quote")):
        for row in r.tables[table]:
            if row["quote_verified"] is not True:
                yield _at("not_verified", table, row, column)
    for grant in r.tables["opportunities"]:
        for side, field in enumerate(DATE_FIELDS):
            basis = grant[f"{field}_basis"]
            if (grant[field] is None) != (basis == "unknown"):
                yield _at("wrong_basis", "opportunities", grant, f"{field}_basis")
            elif basis == "stated" and not _states_date(r, grant, side):
                yield _at("no_quote", "opportunities", grant, field)
        source = grant["funding_source"]
        if (grant["funding_max"] is None) != (source is None):
            yield _at("wrong_source", "opportunities", grant, "funding_source")
        for field in AMOUNTS:
            # Only the maximum can come from the pipeline.
            stated = field == "funding_min" or source != "federal_default"
            if (
                stated
                and grant[field] is not None
                and not _states_amount(r, grant, field)
            ):
                yield _at("no_quote", "opportunities", grant, field)


def _dates(r: Release) -> Iterator[Problem]:
    for grant in r.tables["opportunities"]:
        start, end = (grant[field] for field in DATE_FIELDS)
        if start and end and end < start:
            yield _at("closes_before_it_opens", "opportunities", grant, "close_date")
        if grant["status"] != status(start, end, grant["intake_type"], r.day):
            yield _at("wrong_status", "opportunities", grant, "status")


def _amounts(r: Release) -> Iterator[Problem]:
    rows = r.tables["federal_caps"]
    caps = {row[name] for row in rows for name in CAPS} - {None}
    if not caps:
        yield Problem("no_federal_cap", "federal_caps")
    for name in CAPS:
        if any(row[name] is not None and row[name] < 0 for row in rows):
            yield Problem("negative", "federal_caps", column=name)
    for grant in r.tables["opportunities"]:
        low, high = grant["funding_min"], grant["funding_max"]
        if low is not None and high is not None and low > high:
            yield _at("minimum_above_maximum", "opportunities", grant, "funding_min")
        for field in AMOUNTS:
            value = grant[field]
            if value is None:
                continue
            if value < 0:
                yield _at("negative", "opportunities", grant, field)
            if field == "funding_max" and grant["funding_source"] == "federal_default":
                if value not in caps:
                    yield _at("not_a_federal_cap", "opportunities", grant, field)
            # A grant names no funding category, so the lowest cap counts.
            elif caps and value > min(caps) and not _states_amount(r, grant, field):
                yield _at("above_federal_cap", "opportunities", grant, field)


def _page_hashes(record: dict | None) -> list[str] | None:
    """Of the texts a state's data came from. None: not known."""
    if record and record.get("fetch_status") == "no_public_page":
        return []
    source = record and record.get("extracted_from")
    return sorted(source["pages"].values()) if source else None


def _fewer(r: Release, table: str) -> list[str]:
    """The states with fewer rows than in the last release."""
    if r.old is None:
        return []
    old_rows = r.old.grants if table == "opportunities" else r.old.rules
    old = Counter(row["state_abb"] for row in old_rows.values())
    new = Counter(row["state_abb"] for row in r.tables[table])
    return [state for state in sorted(old) if new[state] < old[state]]


def _loss(r: Release, state: str) -> str | None:
    """Why a state may not have fewer grants, or None when a page text changed."""
    record = r.old_inputs.get(state)
    old, new = _page_hashes(record), _page_hashes(r.inputs.get(state))
    days = {
        str(grant["last_checked"])
        for grant in r.old.grants.values()
        if grant["state_abb"] == state
    }
    if old is None or new is None or days != {record["last_checked"]}:
        return "cannot_compare_pages"
    return "fewer_grants_same_pages" if old == new else None


def _drops(r: Release) -> Iterator[Problem]:
    for row in r.tables["states"]:
        record = r.inputs.get(row["state_abb"], {})
        found = [record.get("fetch_status"), record.get("last_checked")]
        day = row["last_checked"]
        if found != [row["fetch_status"], None if day is None else str(day)]:
            yield _at("not_built_from_input", "states", row)
    for state in _fewer(r, "opportunities"):
        if reason := _loss(r, state):
            yield Problem(reason, "opportunities", _known_state(state))


def _freshness(r: Release) -> Iterator[Problem]:
    may_be_old = {
        row["state_abb"]
        for row in r.tables["states"]
        if row["fetch_status"] in ("failed", "no_public_page")
    }
    for table in ("states", "opportunities"):
        for row in r.tables[table]:
            day, exempt = row["last_checked"], row["state_abb"] in may_be_old
            if day is not None and day > r.day:
                yield _at("in_the_future", table, row, "last_checked")
            elif not exempt and day is None:
                yield _at("missing", table, row, "last_checked")
            elif not exempt and (r.day - day).days > MAX_AGE_DAYS:
                yield _at("too_old", table, row, "last_checked")


# People


def _text_problem(
    r: Release, kind: str, column: str, value: str, state: str | None, row: dict
) -> str | None:
    """Why a value may not be published, by the kind of its column."""
    if kind == "id":
        return None if _known_id(value) else "not_an_id"
    if kind == "state":
        return None if _known_state(value) else "not_a_state"
    if kind == "state_name":
        return None if value == STATE_NAMES.get(state) else "not_a_state"
    if kind == "model":
        return None if _MODEL.fullmatch(value) else "not_a_model"
    if kind == "field":
        fields = {*r.schema["opportunities"], *r.schema["states"]}
        return None if value in fields else "not_a_column"
    if kind == "url":
        return None if value in r.urls.get(state, ()) else "not_a_registered_page"
    if state not in r.offices:
        return "no_page_text"
    offices = r.offices[state]
    if kind == "contact":
        return None if offices.has_form(column, value) else "not_an_office"
    if kind == "application_contact":
        fits = fits_method(row["application_method"], value, offices)
        return None if fits else "not_an_office"
    if kind not in ("text", "agency"):
        raise ValueError("unknown kind")
    return "person" if offices.shows_person(value, bare=kind == "agency") else None


def _quote_problem(r: Release, row: dict, states: list[str]) -> str | None:
    """A contact quote is read without its value, as at extraction: "5 Elm Dr." is
    no doctor."""
    if any(state not in r.offices for state in states):
        return "no_page_text"
    quote, field, owner = row["quote"], row["field"], row["opportunity_id"]
    if field not in (*CONTACTS, CONTACT):
        shown = any(r.offices[state].shows_person(quote) for state in states)
        return "person" if shown else None
    if owner:
        values = [(states[0], r.grants[owner][CONTACT])] if field == CONTACT else []
    else:
        values = [
            (contact["state_abb"], contact[field])
            for contact in r.tables["states"]
            if field in CONTACTS and contact["contact_source_url"] == row["source_url"]
        ]
    losses = [
        contact_loss(quote, value, r.offices[state])
        for state, value in values
        if state in r.offices
    ]
    return None if None in losses else (losses or ["quote_without_value"])[0]


def _evidence_people(r: Release) -> Iterator[Problem]:
    """A quote without a grant belongs to a state that has its page."""
    for row in r.tables["evidence"]:
        if row["opportunity_id"] is None:
            url = row["source_url"]
            states = sorted(state for state, urls in r.urls.items() if url in urls)
        else:
            grant = r.grants.get(row["opportunity_id"])
            states = [grant["state_abb"]] if grant else []
        place = row | {"state_abb": states[0] if len(states) == 1 else None}
        if not states:
            yield _at("unknown_state", "evidence", place, "source_url")
            continue
        for column, kind in TEXT_COLUMNS["evidence"].items():
            if row[column] is None:
                continue
            if kind == "quote":
                reason = _quote_problem(r, row, states)
            else:
                reason = _text_problem(r, kind, column, row[column], states[0], row)
            if reason:
                yield _at(reason, "evidence", place, column)


def _changes_people(r: Release) -> Iterator[Problem]:
    """Both files must hold only what the two releases give. New values stand in the
    tables too; titles and old values are read here."""
    text = r.files["changes.csv"].decode("utf-8")
    header, *rows = csv.reader(io.StringIO(text, newline=""))
    if tuple(header) != Change._fields or set(map(tuple, rows)) - set(r.changes):
        yield Problem("text_not_from_tables", "changes.csv")
    for change in r.changes:
        kinds = TEXT_COLUMNS[change.table]
        fields = [("title", kinds.get("title", "text"), change.title)]
        kind = kinds.get(change.field)
        if kind in ("text", "agency", "url"):
            fields.append(("old_value", kind, change.old_value))
            fields.append(("new_value", kind, change.new_value))
        for column, kind, value in fields:
            state = change.state_abb
            if value and (reason := _text_problem(r, kind, column, value, state, {})):
                key = change.requirement_id or change.opportunity_id
                yield Problem(
                    reason, "changes.csv", _known_state(state), _known_id(key), column
                )
    if _xml_texts(r.files["feed.xml"]) - _xml_texts(r.feed.encode()):
        yield Problem("text_not_from_tables", "feed.xml")


def _xml_texts(data: bytes) -> set[str]:
    found = set()
    for element in ET.fromstring(data).iter():
        found |= {element.tag, element.text or "", element.tail or ""}
        found |= {*element.attrib, *element.attrib.values()}
    return found


def _people(r: Release) -> Iterator[Problem]:
    for table, columns in r.schema.items():
        for name, column in columns.items():
            is_text = column.kind.startswith("VARCHAR") and not column.values
            if is_text and name not in TEXT_COLUMNS.get(table, {}):
                yield Problem("unknown_text_column", table, column=name)
    for table, kinds in TEXT_COLUMNS.items():
        if table == "evidence":
            continue
        for row in r.tables[table]:
            state = "US" if table == "federal_caps" else row["state_abb"]
            for column, kind in kinds.items():
                if row[column] is None:
                    continue
                reason = _text_problem(r, kind, column, row[column], state, row)
                if reason:
                    yield _at(reason, table, row | {"state_abb": state}, column)
    yield from _evidence_people(r)
    yield from _changes_people(r)


# Eval


def _is_score(value: Any) -> bool:
    return type(value) in (int, float) and 0 <= value <= 1


def _eval(r: Release) -> Iterator[Problem]:
    states, score = r.report["states"], r.report["overall"]["score"]
    for state in sorted(SELECTED):
        entry = states.get(state) or {"missing_prediction": True}
        if "missing_prediction" in entry or "invalid_prediction" in entry:
            yield Problem("no_answer", state=state)
    if (
        states.keys() != SELECTED
        or r.report["scorer_version"] != SCORER_VERSION
        or not _is_score(score)
    ):
        yield Problem("incomplete_report")
        return
    path = r.fixtures / "baseline.json"
    if not path.exists():
        yield Problem("no_baseline")
        return
    baseline, current = load_json(path), baseline_doc(r.report, r.fixtures)
    same = all(baseline[key] == current[key] for key in ("fixtures", "scorer_version"))
    if not same or not _is_score(baseline["overall"]):
        yield Problem("baseline_of_other_answers")
    elif score < baseline["overall"]:
        yield Problem("below_baseline")


# The whole gate

CHECKS: dict[str, Callable[[Release], Iterable[Problem]]] = {
    "coverage": _coverage,
    "schema": _schema,
    "evidence": _evidence,
    "dates": _dates,
    "amounts": _amounts,
    "drops": _drops,
    "freshness": _freshness,
    "people": _people,
    "eval": _eval,
}


def _warnings(r: Release) -> Iterator[Problem]:
    for state in _fewer(r, "opportunities"):
        if not _loss(r, state):
            yield Problem("fewer_grants", "opportunities", _known_state(state))
    for state in _fewer(r, "requirements"):
        yield Problem("fewer_rules", "requirements", _known_state(state))
    for row in r.tables["states"]:
        if row["fetch_status"] == "failed":
            yield _at("failed", "states", row, "fetch_status")
    for row in r.tables["opportunities"]:
        if row["review_status"] == "flagged":
            yield _at("flagged", "opportunities", row, "review_status")


def _run(
    name: str, check: Callable[[Release], Iterable[Problem]], r: Release
) -> tuple[list[dict], str | None]:
    """What a check found, each once, and the kind of error it stopped with."""
    found, crash = [], None
    try:
        for problem in check(r):
            found.append({"check": name, **problem._asdict()})
    except Exception as exc:  # noqa: BLE001 - the message could repeat a value
        crash = type(exc).__name__
    unique = {json.dumps(item): item for item in found}
    return list(unique.values()), crash


def judge(r: Release) -> dict[str, Any]:
    """Run every check, whatever the others found."""
    problems = []
    for name, check in CHECKS.items():
        found, crash = _run(name, check, r)
        problems += found
        if crash:
            problems.append({"check": name, **Problem(f"crashed:{crash}")._asdict()})
    warnings, crash = _run("warnings", _warnings, r)
    if crash:
        problems.append({"check": "warnings", **Problem(f"crashed:{crash}")._asdict()})
    return {
        "passed": not problems,
        "first_release": r.old is None,
        "problems": problems,
        "warnings": [
            {key: value for key, value in warning.items() if key != "check"}
            for warning in warnings
        ],
    }
