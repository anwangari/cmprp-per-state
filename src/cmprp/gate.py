"""Gate stage: may a built release be published? Changes no file.

What a check cannot decide is a problem. Problems never repeat a value of the data.
"""

import csv
import io
import json
import os
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from hashlib import sha256
from pathlib import Path
from typing import Any, NamedTuple

import duckdb

from .build import CONTACTS, BuildError, load_state_file, read_release, write_table
from .changes import (
    AUTHOR,
    KINDS,
    Change,
    Tables,
    find_changes,
    link,
    to_csv,
    to_feed,
)
from .dates import DATE_FIELDS, grant_dates, read_quote, status
from .eval import (
    DEFAULT_FIXTURES,
    SELECTED,
    baseline_doc,
    is_complete,
    is_score,
    load_json,
)
from .evidence import (
    AMOUNTS,
    CONTACT,
    Page,
    contact_loss,
    fits_method,
    supports_amount,
)
from .fetch_all import Store, StoreError
from .people import Offices, code_shows_contact
from .registry import STATE_NAMES
from .release import (
    MANIFEST,
    PACKAGE,
    RELEASE_FILES,
    datapackage,
    digests,
    is_regular,
    manifest,
)
from .schema import KEYS, Column, load_columns, load_extraction_schema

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
# The same for `changes.csv`. "old" and "new" are read as the column they come from.
CHANGE_COLUMNS = {
    "release_date": "day",
    "table": "table",
    "change": "change",
    "state_abb": "state",
    "opportunity_id": "id",
    "requirement_id": "id",
    "title": "text",
    "field": "column",
    "old_value": "old",
    "new_value": "new",
}
_FORMS = {"DATE": r"\d{4}-\d\d-\d\d", "DECIMAL(14,2)": r"-?\d+\.\d\d"}
_ID = re.compile(r"[0-9a-f]{16}")
# provider/model, or provider/vendor/model as OpenRouter, Groq and Together name them.
# A path on a disk has an empty part ("name//home/...") or more parts.
_PART = "[A-Za-z0-9](?:[A-Za-z0-9._:-]*[A-Za-z0-9])?"
_MODEL = re.compile(rf"{_PART}(?:/{_PART}){{1,2}}")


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
    digests: dict[str, dict[str, Any]]  # of every file but the manifest
    as_csv: dict[str, bytes | None]  # each Parquet table as the build writes it
    inputs: dict[str, dict]
    input_hashes: dict[str, str]
    old: Tables | None
    old_inputs: dict[str, dict]
    pages: dict[str, list[Page]]
    stored: dict[str, dict[str, str | None]]  # hash of the text of each URL
    report: Any
    fixtures: Path

    @cached_property
    def grants(self) -> dict[str, dict]:
        return {row["opportunity_id"]: row for row in self.tables["opportunities"]}

    @cached_property
    def quotes(self) -> dict[str | None, dict[str, list[str]]]:
        """The verified quotes by grant, then by field."""
        found = defaultdict(lambda: defaultdict(list))
        for row in self.tables["evidence"]:
            if row["quote_verified"] is True:
                found[row["opportunity_id"]][row["field"]].append(row["quote"])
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
    def urls(self) -> dict[str, set[str]]:
        """The registered pages of each state. One that kept old data can name a page
        that is no longer registered."""
        return _urls(self.inputs, self.stored)

    @cached_property
    def old_urls(self) -> dict[str, set[str]]:
        return _urls(self.old_inputs, {})

    @cached_property
    def offices(self) -> dict[str, Offices]:
        """As at extraction: from the pages of the state that ever loaded.

        The page of a state that kept old data may have changed or gone since. Its
        verified quotes are what is left of the text it was read from.
        """
        found = {}
        for state, record in self.inputs.items():
            urls = [page.url for page in self.pages.get(state, [])]
            texts = [page.text for page in self.pages.get(state, [])]
            if record.get("fetch_status", "ok") != "ok":
                urls += sorted(self.urls[state])
                texts += self._quotes_of(state)
            elif not texts:
                continue
            found[state] = Offices(urls, texts)
        return found

    def _quotes_of(self, state: str) -> list[str]:
        rules = self.tables["requirements"]
        rows = [(r, r["evidence_quote"]) for r in rules if r["state_abb"] == state]
        for row in self.tables["evidence"]:
            owner = self.grants.get(row["opportunity_id"], {}).get("state_abb")
            if owner == state or not owner and row["source_url"] in self.urls[state]:
                rows.append((row, row["quote"]))
        return [quote for row, quote in rows if quote and row["quote_verified"] is True]


def _urls(records: dict[str, dict], stored: dict[str, dict]) -> dict[str, set[str]]:
    found = defaultdict(set)
    for state, pages in stored.items():
        found[state] |= pages.keys()
    for state, record in records.items():
        source = record.get("extracted_from") or {"pages": {}}
        found[state] |= {record.get("program_page_url"), *source["pages"]} - {None}
    return found


# Reading


def _refuse_links(folder: Path, names: Iterable[str]) -> None:
    """A link would be read from elsewhere, or be taken for a missing file."""
    for name in names:
        if os.path.lexists(folder / name) and not is_regular(folder / name):
            raise GateError("not_a_regular_file", name)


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
    _refuse_links(folder, (path.name for path in sorted(folder.glob("*.json"))))
    try:
        records = {p.stem: load_state_file(p) for p in sorted(folder.glob("*.json"))}
    except BuildError as exc:
        raise GateError("invalid_state_file", exc.file) from None
    if not records:
        raise GateError("no_state_file", folder.name)
    return records


def _read_store(folder: Path) -> tuple[dict[str, list[Page]], dict[str, dict]]:
    """By state: the last good page texts, and the hash of each URL or None."""
    pages, stored = defaultdict(list), defaultdict(dict)
    try:
        # Opening a store writes to it, so open a copy.
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copyfile(folder / "fetch.json", Path(tmp, "fetch.json"))
            shutil.copytree(folder / "pages", Path(tmp, "pages"))
            store = Store(Path(tmp))
            for (state, url), record in store.records.items():
                stored[state][url] = record.sha256 if record.last_ok else None
                if record.last_ok:
                    text = store.path(state, url).read_bytes().decode("utf-8")
                    pages[state].append(Page(url, text))
    except (OSError, StoreError, UnicodeDecodeError):
        raise GateError("unreadable", "fetch.json") from None
    return dict(pages), dict(stored)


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
    names = [*CHANGE_FILES, *(f"{table}.csv" for table in KEYS)]
    parquet = [f"{table}.parquet" for table in KEYS]
    _refuse_links(release, [*parquet, *names, *RELEASE_FILES])
    if previous:
        _refuse_links(previous, parquet)
    columns, tables, as_csv = _read_tables(release, schema)
    files = {}
    for name in names:
        try:
            files[name] = (release / name).read_bytes()
        except OSError:
            raise GateError("unreadable", name) from None
    for name in RELEASE_FILES:  # a release that is not published yet has none
        if is_regular(release / name):
            try:
                load_json(release / name)
                files[name] = (release / name).read_bytes()
            except (OSError, ValueError, RecursionError):
                raise GateError("unreadable", name) from None
    try:
        old = read_release(previous) if previous else None
    except BuildError as exc:
        raise GateError(exc.kind, exc.file) from None
    try:
        scores = load_json(report)
    except (OSError, ValueError, RecursionError):
        raise GateError("unreadable", report.name) from None
    pages, stored = _read_store(store)
    return Release(
        day=day,
        schema=schema,
        names={path.name for path in release.iterdir()},
        columns=columns,
        tables=tables,
        files=files,
        digests=digests(release),
        as_csv=as_csv,
        inputs=_read_inputs(inputs),
        input_hashes={
            path.stem: sha256(path.read_bytes()).hexdigest()
            for path in sorted(inputs.glob("*.json"))
        },
        old=old,
        old_inputs=_read_inputs(previous_inputs) if previous_inputs else {},
        pages=pages,
        stored=stored,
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
    if r.names & {*RELEASE_FILES}:  # both or none
        expected_files |= {*RELEASE_FILES}
    if r.names != expected_files:
        yield Problem("unexpected_file")
    yield from _links(r)
    if r.files["changes.csv"] != to_csv(r.changes).encode():
        yield Problem("differs_from_tables", "changes.csv")
    if r.files["feed.xml"] != r.feed.encode():
        yield Problem("differs_from_tables", "feed.xml")
    yield from _release_files(r)


def _release_files(r: Release) -> Iterator[Problem]:
    """Both files must be what this release and the dictionary give."""
    if PACKAGE in r.files and r.files[PACKAGE] != datapackage(r.schema):
        yield Problem("differs_from_dictionary", PACKAGE)
    if MANIFEST in r.files:
        wanted = manifest(r, r.digests)
        if r.files[MANIFEST] != wanted:
            found, wanted = json.loads(r.files[MANIFEST]), json.loads(wanted)
            found = found if isinstance(found, dict) else {}
            wrong = [key for key in wanted if found.get(key) != wanted[key]]
            for key in wrong or [None]:
                yield Problem("differs_from_release", MANIFEST, column=key)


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
    with_rows = {
        row["state_abb"]
        for table in ("opportunities", "requirements")
        for row in r.tables[table]
    }
    grants = Counter(row["state_abb"] for row in r.tables["opportunities"])
    is_open = Counter(
        row["state_abb"] for row in r.tables["opportunities"] if row["status"] == "open"
    )
    for row in r.tables["states"]:
        state, found = row["state_abb"], [row[field] for field in CONTACTS]
        if any(value is not None for value in found):
            for column in ("contact_source_url", "contact_verified"):
                if row[column] is None:
                    yield _at("missing", "states", row, column)
        has_page = row["fetch_status"] != "no_public_page"
        if row["has_public_page"] != has_page:
            yield _at("contradiction", "states", row, "has_public_page")
        if (row["program_page_url"] is not None) != has_page:
            yield _at("contradiction", "states", row, "program_page_url")
        if not has_page and (state in with_rows or {*found, row["agency"]} != {None}):
            yield _at("data_without_page", "states", row)
        for column, count in (("opportunity_count", grants), ("open_count", is_open)):
            if row[column] != count[state]:
                yield _at("wrong_count", "states", row, column)


def _states_amount(r: Release, grant: dict, field: str) -> bool:
    """As at extraction, when a maximum that the pipeline filled in was not there."""
    if grant["funding_source"] == "federal_default":
        grant = grant | {
            "funding_max": None if field == "funding_min" else grant[field]
        }
    return supports_amount(grant, field, r.quotes[grant["opportunity_id"]])


def _date_problems(r: Release, grant: dict) -> Iterator[Problem]:
    """Work the dates out again, as the build did: a range is stored under one field
    and states both, and a derived date still comes from quotes."""
    readings = [
        reading
        for field in DATE_FIELDS
        for quote in r.quotes[grant["opportunity_id"]][field]
        if (reading := read_quote(field, quote))
    ]
    wanted = grant_dates(readings, grant["intake_type"], r.day)
    for field in DATE_FIELDS:
        basis = f"{field}_basis"
        if (grant[field] is None) != (grant[basis] == "unknown"):
            yield _at("wrong_basis", "opportunities", grant, basis)
        elif any(grant[name] != wanted[name] for name in (field, basis)):
            yield _at("not_from_quotes", "opportunities", grant, field)


def _contact_problems(r: Release) -> Iterator[Problem]:
    """Every published contact needs a quote that holds it. The quote was found on the
    page when the data was read, so today's text is not asked."""
    quotes = [row for row in r.tables["evidence"] if row["quote_verified"] is True]
    contacts = [
        ("opportunities", grant, CONTACT, grant["opportunity_id"], None)
        for grant in r.tables["opportunities"]
    ]
    contacts += [
        ("states", row, field, None, row["contact_source_url"])
        for row in r.tables["states"]
        for field in CONTACTS
    ]
    for table, row, field, owner, url in contacts:
        offices = r.offices.get(row["state_abb"]) or Offices([], [])
        if row[field] is not None and not any(
            quote["field"] == field
            and quote["opportunity_id"] == owner
            # A grant has no column for the page of its contact; its quote has.
            and (owner or quote["source_url"] == url)
            and not contact_loss(quote["quote"], row[field], offices)
            for quote in quotes
        ):
            yield _at("no_quote", table, row, field)


def _evidence(r: Release) -> Iterator[Problem]:
    for table, column in (("requirements", "evidence_quote"), ("evidence", "quote")):
        for row in r.tables[table]:
            if row["quote_verified"] is not True:
                yield _at("not_verified", table, row, column)
    for grant in r.tables["opportunities"]:
        yield from _date_problems(r, grant)
        source = grant["funding_source"]
        if (grant["funding_max"] is None) != (source is None):
            yield _at("wrong_source", "opportunities", grant, "funding_source")
        for field in AMOUNTS:
            # Only the maximum can come from the pipeline.
            if field == "funding_max" and source == "federal_default":
                continue  # `amounts` compares it with the cap
            if grant[field] is not None and not _states_amount(r, grant, field):
                yield _at("no_quote", "opportunities", grant, field)
    yield from _contact_problems(r)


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
    for name in (*CAPS, "max_duration_months"):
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
            # A grant names no funding category, so only the lowest cap is sure.
            cap = min(caps, default=0)
            if field == "funding_max" and grant["funding_source"] == "federal_default":
                if value != cap:
                    yield _at("not_the_lowest_cap", "opportunities", grant, field)
            elif value > cap and not _states_amount(r, grant, field):
                yield _at("above_federal_cap", "opportunities", grant, field)


def _page_hashes(record: dict | None) -> set[str] | None:
    """Of the texts a state's data came from. None: not known."""
    if record and record.get("fetch_status") == "no_public_page":
        return set()
    source = record and record.get("extracted_from")
    return set(source["pages"].values()) or None if source else None


def _fewer(r: Release, table: str) -> list[str]:
    """The states with fewer rows than in the last release."""
    if r.old is None:
        return []
    old_rows = r.old.grants if table == "opportunities" else r.old.rules
    old = Counter(row["state_abb"] for row in old_rows.values())
    new = Counter(row["state_abb"] for row in r.tables[table])
    return [state for state in sorted(old) if new[state] < old[state]]


def _loss(r: Release, state: str) -> str | None:
    """Why a state may not have fewer grants, or None when a text is new or gone.
    A text that only moved, or stands on one more page, is neither."""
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
        if row["fetch_status"] == "ok":
            pages = (record.get("extracted_from") or {}).get("pages")
            stored = r.stored.get(row["state_abb"], {}).items()
            if not pages:
                yield _at("cannot_compare_pages", "states", row)
            elif pages != {url: text for url, text in stored if text}:
                yield _at("not_read_from_store", "states", row)
    if "US" not in r.inputs and any(
        row["state_abb"] == "US" for row in r.tables["requirements"]
    ):
        yield Problem("not_built_from_input", "requirements", "US")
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
    days = {row["state_abb"]: row["last_checked"] for row in r.tables["states"]}
    for row in r.tables["opportunities"]:
        if row["last_checked"] != days.get(row["state_abb"]):
            yield _at("not_the_day_of_its_state", "opportunities", row, "last_checked")


# People


def _model_problem(value: str) -> str | None:
    if code_shows_contact(value):
        return "person"
    return None if _MODEL.fullmatch(value) else "not_a_model"


def _input_models(r: Release) -> Iterator[Problem]:
    """The manifest names every model, also of a page that gave no grant."""
    for state, record in r.inputs.items():
        for page in record["pages"]:
            if reason := _model_problem(page["extracted_by"]):
                yield Problem(reason, state=_known_state(state), column="extracted_by")


def _text_problem(
    r: Release,
    kind: str,
    column: str,
    value: str,
    state: str | None,
    row: dict,
    old: bool = False,
) -> str | None:
    """Why a value may not be published, by the kind of its column. An `old` value
    comes from the last release: its page may be gone."""
    if kind == "id":
        return None if _known_id(value) else "not_an_id"
    if kind == "state":
        return None if _known_state(value) else "not_a_state"
    if kind == "state_name":
        return None if value == STATE_NAMES.get(state) else "not_a_state"
    if kind == "field":
        evidence = load_extraction_schema()["properties"]["evidence"]
        fields = evidence["items"]["properties"]["field"]["enum"]
        return None if value in fields else "not_a_field"
    is_portal = kind == CONTACT and row["application_method"] == "online"
    if kind == "model":
        return _model_problem(value)
    is_code = kind == "url" or column == "contact_page_url" or is_portal
    if is_code and code_shows_contact(value):
        return "person"
    if kind == "url":
        urls = r.urls.get(state, set()) | (
            r.old_urls.get(state, set()) if old else set()
        )
        return None if value in urls else "not_a_registered_page"
    offices = r.offices.get(state) or (Offices([], []) if old else None)
    if offices is None:
        return "no_page_text"
    if kind == "contact":
        return None if offices.has_form(column, value) else "not_an_office"
    if kind == CONTACT:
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
            if field in CONTACTS
            and contact["state_abb"] in states
            and contact["contact_source_url"] == row["source_url"]
        ]
    losses = [contact_loss(quote, value, r.offices[state]) for state, value in values]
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


def _change_problem(r: Release, change: Change, name: str, value: str) -> str | None:
    """Why one cell of `changes.csv` may not be published."""
    kind, column = CHANGE_COLUMNS.get(name), change.field
    if kind == "day":
        return None if value == r.day.isoformat() else "another_day"
    if kind in ("table", "change", "column"):
        lists = {"table": KEYS, "change": KINDS, "column": r.schema[change.table]}
        return None if value in lists[kind] else "not_in_list"
    row: dict = {}
    if kind in ("old", "new"):
        found = r.schema[change.table][column]
        if found.values:
            return None if {*value.split("|")} <= {*found.values} else "not_in_list"
        if form := _FORMS.get(found.kind):
            return None if re.fullmatch(form, value) else "unreadable"
        if kind == "old" and column in (CONTACT, *CONTACTS):
            return "old_contact"  # it may be a personal one that was corrected
        kind = TEXT_COLUMNS[change.table].get(column)
        row = r.grants.get(change.opportunity_id, {})
    if kind is None:
        return "unknown_text_column"
    return _text_problem(r, kind, column, value, change.state_abb, row, old=True)


def _changes_people(r: Release) -> Iterator[Problem]:
    """The file must hold only what the two releases give, and every cell is read."""
    text = r.files["changes.csv"].decode("utf-8")
    header, *rows = csv.reader(io.StringIO(text, newline=""))
    if tuple(header) != Change._fields or set(map(tuple, rows)) - set(r.changes):
        yield Problem("text_not_from_tables", "changes.csv")
    for change in r.changes:
        key = _known_id(change.requirement_id or change.opportunity_id)
        for name, value in change._asdict().items():
            if value and (reason := _change_problem(r, change, name, value)):
                state = _known_state(change.state_abb)
                yield Problem(reason, "changes.csv", state, key, name)


def _feed_people(r: Release) -> Iterator[Problem]:
    """The same for every text and attribute of the feed."""
    if _xml_texts(r.files["feed.xml"]) - _xml_texts(r.feed.encode()):
        yield Problem("text_not_from_tables", "feed.xml")
    # These are read as cells of `changes.csv`; here only what stands around them is.
    cells = {v for c in r.changes for v in (c.title, c.old_value, c.new_value)} - {""}
    cells = sorted(cells, key=lambda cell: (-len(cell), cell))
    links = {
        link(url)
        for urls in (r.urls, r.old_urls)
        for found in urls.values()
        for url in found
        if not code_shows_contact(url)
    }
    fixed = {
        ("link", "rel"): {"alternate"},
        ("content", "type"): {"text"},
        ("link", "href"): links,
        "updated": {f"{r.day.isoformat()}T00:00:00Z"},
        "name": {AUTHOR},
        **{key: {""} for key in ("feed", "author", "entry", "link")},
    }
    for element in ET.fromstring(r.feed.encode()).iter():
        tag, text = element.tag.rpartition("}")[2], (element.text or "").strip()
        found = [((tag, name), value) for name, value in element.attrib.items()]
        found += [(tag, text), ("entry", (element.tail or "").strip())]
        for place, value in found:
            name = place if isinstance(place, str) else place[1]
            if place == "id":
                is_good = re.fullmatch(r"urn:uuid:[0-9a-f-]{36}", value)
            elif place in ("title", "content"):
                for cell in cells:
                    value = value.replace(cell, " ; ")
                is_good = not Offices([], []).shows_person(value, bare=True)
            else:
                is_good = value in fixed.get(place, ())
            if not is_good:
                yield Problem("person_or_unknown_text", "feed.xml", column=name)


def _json_texts(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, dict):
        value = [*value, *value.values()]
    return set().union(*map(_json_texts, value)) if isinstance(value, list) else set()


def _release_people(r: Release) -> Iterator[Problem]:
    """Every text of the two files but the release date and the dictionary's."""
    known = {*r.schema, r.day.isoformat()}
    for columns in r.schema.values():
        for name, column in columns.items():
            known |= {name, column.meaning, *(column.values or [])}
    for file in RELEASE_FILES:
        data = json.loads(r.files.get(file, b"{}"))
        models = set()
        if file == MANIFEST and isinstance(data, dict):
            models = _json_texts(data.get("models"))
        for model in models:
            if reason := _model_problem(model):
                yield Problem(reason, file, column="models")
        for text in _json_texts(data) - known - models:
            is_hash = re.fullmatch("[0-9a-f]{64}", text)
            if not is_hash and Offices([], []).shows_person(text, bare=True):
                yield Problem("person", file)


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
    yield from _feed_people(r)
    yield from _input_models(r)
    yield from _release_people(r)


# Eval


def _eval(r: Release) -> Iterator[Problem]:
    for state in sorted(SELECTED):
        entry = r.report["states"].get(state) or {"missing_prediction": True}
        if "missing_prediction" in entry or "invalid_prediction" in entry:
            yield Problem("no_answer", state=state)
    path = r.fixtures / "baseline.json"
    if not path.exists():
        yield Problem("no_baseline")
        return
    if r.report["states"].keys() != SELECTED or not is_complete(r.report, r.fixtures):
        yield Problem("incomplete_report")
        return
    baseline, current = load_json(path), baseline_doc(r.report, r.fixtures)
    same = all(baseline[key] == current[key] for key in ("fixtures", "scorer_version"))
    scores = [baseline["overall"], *baseline["states"].values()]
    if (
        not same
        or baseline["states"].keys() != SELECTED
        or not all(map(is_score, scores))
    ):
        yield Problem("baseline_of_other_answers")
    elif current["overall"] < baseline["overall"]:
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
