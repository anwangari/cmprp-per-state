"""Build stage: load one JSON file per state and write the five tables."""

import hashlib
import json
import math
import tempfile
import unicodedata
from collections import Counter
from collections.abc import Iterator
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, NamedTuple

import duckdb
from jsonschema import Draft202012Validator

from .dates import DATE_FIELDS, grant_dates, read_quote
from .schema import create_tables, load_extraction_schema, load_state_file_schema

CONTACTS = ("contact_email", "contact_phone", "mailing_address", "contact_page_url")
_ORDER = {
    "opportunities": "opportunity_id",
    "requirements": "requirement_id",
    "states": "state_abb",
    "federal_caps": "category",
    "evidence": "ALL",
}


class BuildError(Exception):
    """Names the file and place of a problem, never the value found there."""

    def __init__(self, kind: str, file: str, location: str) -> None:
        super().__init__(f"{kind}: {file} {location}")
        self.kind = kind
        self.file = file
        self.location = location

    def as_dict(self) -> dict[str, str]:
        return {"error": self.kind, "file": self.file, "location": self.location}


class Row(NamedTuple):
    table: str
    file: str
    location: str
    values: dict[str, Any]


# Reading and checking


def _reject_constant(name: str) -> None:
    raise ValueError(f"not JSON: {name}")


def _parse_float(text: str, file: str) -> float:
    """Reject a non-zero number that would be stored as 0.00, a stated amount."""
    value = float(text)
    try:
        exact = Decimal(text).copy_abs()  # abs() would round
    except InvalidOperation:  # exponent beyond what Decimal can hold
        exact = None
    if exact is None or math.isinf(value):
        raise BuildError("number_out_of_range", file, "$")
    if 0 < exact < Decimal("0.01"):
        raise BuildError("number_below_one_cent", file, "$")
    return value


def _read_json(path: Path) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(
            text,
            parse_constant=_reject_constant,
            parse_float=lambda number: _parse_float(number, path.name),
        )
        # A lone surrogate parses but cannot be hashed or stored.
        json.dumps(data, ensure_ascii=False).encode()
    except json.JSONDecodeError as exc:
        where = f"line {exc.lineno} column {exc.colno}"
        raise BuildError("invalid_json", path.name, where) from None
    except (ValueError, OSError, RecursionError):
        raise BuildError("invalid_json", path.name, "$") from None
    return data


def _check_schema(data: Any, schema: dict, file: str, base: str = "$") -> None:
    validator = Draft202012Validator(
        schema, format_checker=Draft202012Validator.FORMAT_CHECKER
    )
    error = min(validator.iter_errors(data), key=lambda e: e.json_path, default=None)
    if error is None:
        return
    location = base + error.json_path.removeprefix("$")
    if error.validator == "required":
        missing = next(k for k in error.validator_value if k not in error.instance)
        location += f".{missing}"
    raise BuildError(f"schema:{error.validator}", file, location)


def _check_status(record: dict, file: str) -> None:
    status, pages = record["fetch_status"], record["pages"]
    problem = None
    if record["has_public_page"] == (status == "no_public_page"):
        problem = "$.has_public_page"
    elif bool(pages) if status == "no_public_page" else status == "ok" and not pages:
        problem = "$.pages"
    elif status == "ok" and record["last_checked"] is None:
        problem = "$.last_checked"
    if problem:
        raise BuildError("contradiction", file, problem)


def _check_page(page: dict, federal: bool, file: str, base: str) -> None:
    extraction = page["extraction"]
    for key, flags in (page["quote_verified"] or {}).items():
        if len(flags) != len(extraction[key]):
            where = f"{base}.quote_verified.{key}"
            raise BuildError("quote_verified_length", file, where)
    banned = ["federal_caps"]
    if federal:
        banned = ["opportunities", "evidence"]
        for key, value in extraction["state"].items():
            if _clean(value) is not None:
                where = f"{base}.extraction.state.{key}"
                raise BuildError("not_allowed", file, where)
    for key in banned:
        if extraction[key]:
            raise BuildError("not_allowed", file, f"{base}.extraction.{key}")
    _check_indexes(extraction, federal, file, base)


def _check_indexes(extraction: dict, federal: bool, file: str, base: str) -> None:
    for key in ("requirements", "evidence"):
        for i, item in enumerate(extraction[key]):
            indexes = item["opportunity_indexes"]
            where = f"{base}.extraction.{key}[{i}].opportunity_indexes"
            if indexes and (federal or item.get("field") in CONTACTS):
                raise BuildError("not_allowed", file, where)
            for k, index in enumerate(indexes):
                if index >= len(extraction["opportunities"]):
                    kind = "opportunity_index_out_of_range"
                    raise BuildError(kind, file, f"{where}[{k}]")
                if index in indexes[:k]:
                    kind = "repeated_opportunity_index"
                    raise BuildError(kind, file, f"{where}[{k}]")


def _load(path: Path, file_schema: dict, extraction_schema: dict) -> dict:
    record = _read_json(path)
    _check_schema(record, file_schema, path.name)
    if record["state_abb"] != path.stem:
        raise BuildError("name_mismatch", path.name, "$.state_abb")
    federal = record["state_abb"] == "US"
    if not federal:
        _check_status(record, path.name)
    for i, page in enumerate(record["pages"]):
        base = f"$.pages[{i}]"
        _check_schema(
            page["extraction"], extraction_schema, path.name, f"{base}.extraction"
        )
        _check_page(page, federal, path.name, base)
    return record


def _load_all(input_dir: Path) -> list[dict]:
    if not input_dir.is_dir():
        raise BuildError("input_missing", str(input_dir), "$")
    paths = sorted(input_dir.glob("*.json"))
    if not any(path.stem != "US" for path in paths):
        raise BuildError("no_state_file", str(input_dir), "$")
    schemas = load_state_file_schema(), load_extraction_schema()
    return [_load(path, *schemas) for path in paths]


# IDs and the attach rule


def _normalize(title: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", title).casefold().split())


def _hash(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:16]


def opportunity_id(state_abb: str, title: str) -> str:
    """Provisional ID, replaced by #15."""
    return _hash(state_abb, _normalize(title))


def requirement_id(owner: str, kind: str, requirement: str) -> str:
    """Provisional ID, replaced by #15. Owner: opportunity ID, else state code."""
    return _hash(owner, kind, requirement)


def attach(state_abb: str, page: dict, item: dict) -> list[str | None]:
    """IDs of the grants on the same page that an item names, or one null."""
    grants = page["extraction"]["opportunities"]
    # The schema accepts 0.0 as an integer.
    titles = [grants[int(index)]["title"] for index in item["opportunity_indexes"]]
    return [opportunity_id(state_abb, title) for title in titles] or [None]


# Rows


def _clean(value: Any) -> Any:
    """Blank text and empty lists become null. Zero stays zero."""
    if value == [] or (isinstance(value, str) and not value.strip()):
        return None
    return value


def _items(record: dict, key: str) -> Iterator[tuple[dict, int, dict, str]]:
    """Every item of one extraction array: page, index, item, location."""
    for p, page in enumerate(record["pages"]):
        for i, item in enumerate(page["extraction"][key]):
            yield page, i, item, f"$.pages[{p}].extraction.{key}[{i}]"


def _verified(page: dict, key: str, index: int) -> bool | None:
    flags = page["quote_verified"]
    return flags[key][index] if flags else None


def _opportunity_rows(record: dict, file: str) -> list[Row]:
    rows: list[Row] = []
    seen: set[str] = set()
    for page, _, item, where in _items(record, "opportunities"):
        if not _normalize(item["title"]):
            raise BuildError("blank_title", file, f"{where}.title")
        key = opportunity_id(record["state_abb"], item["title"])
        if key in seen:
            raise BuildError("duplicate_opportunity", file, f"{where}.title")
        seen.add(key)
        stated = item["funding_max"] is not None
        values = item | {
            "opportunity_id": key,
            "state_abb": record["state_abb"],
            "state_name": record["state_name"],
            "funding_source": "state_stated" if stated else None,
            "source_url": page["source_url"],
            "last_checked": record["last_checked"],
            "extracted_by": page["extracted_by"],
        }
        rows.append(Row("opportunities", file, where, values))
    return rows


def _add_dates(record: dict, opportunities: list[Row], release: date) -> int:
    """Fill the date columns and status. Returns how many date quotes went unused."""
    readings = {row.values["opportunity_id"]: [] for row in opportunities}
    quotes = []  # the columns each date quote speaks for
    for page, i, item, _ in _items(record, "evidence"):
        if item["field"] not in DATE_FIELDS:
            continue
        verified = _verified(page, "evidence", i)
        reading = read_quote(item["field"], item["quote"]) if verified else None
        columns = set()
        for owner in filter(None, attach(record["state_abb"], page, item)):
            if reading:
                readings[owner].append(reading)
                stated = zip(DATE_FIELDS, reading, strict=True)
                columns |= {(owner, field) for field, day in stated if day}
        quotes.append(columns)
    filled = set()
    for row in opportunities:
        key = row.values["opportunity_id"]
        dates = grant_dates(readings[key], row.values["intake_type"], release)
        row.values.update(dates)
        filled |= {(key, field) for field in DATE_FIELDS if dates[field]}
    return sum(filled.isdisjoint(columns) for columns in quotes)


def _columns(item: dict) -> dict:
    """The item without its grant indexes, which are not a table column."""
    return {k: v for k, v in item.items() if k != "opportunity_indexes"}


def _requirement_rows(record: dict, file: str) -> Iterator[Row]:
    state_abb = record["state_abb"]
    for page, i, item, where in _items(record, "requirements"):
        for owner in attach(state_abb, page, item):
            values = _columns(item) | {
                "requirement_id": requirement_id(
                    owner or state_abb, item["kind"], item["requirement"]
                ),
                "opportunity_id": owner,
                "state_abb": state_abb,
                "scope": "federal" if state_abb == "US" else "state",
                "quote_verified": _verified(page, "requirements", i),
                "source_url": page["source_url"],
            }
            yield Row("requirements", file, where, values)


def _evidence_rows(record: dict, file: str) -> Iterator[Row]:
    for page, i, item, where in _items(record, "evidence"):
        for owner in attach(record["state_abb"], page, item):
            values = _columns(item) | {
                "opportunity_id": owner,
                "quote_verified": _verified(page, "evidence", i),
                "source_url": page["source_url"],
            }
            yield Row("evidence", file, where, values)


def _state_row(record: dict, file: str, opportunities: list[Row]) -> Row:
    values = {k: v for k, v in record.items() if k != "pages"}
    values["opportunity_count"] = len(opportunities)
    values["open_count"] = sum(row.values["status"] == "open" for row in opportunities)
    for page in record["pages"]:
        found = {k: _clean(v) for k, v in page["extraction"]["state"].items()}
        agency = found.pop("agency")
        values["agency"] = values.get("agency") or agency
        if "contact_source_url" not in values and any(found.values()):
            values |= found | {"contact_source_url": page["source_url"]}
    return Row("states", file, "$", values)


def _drop_repeats(rows: Iterator[Row]) -> tuple[list[Row], int]:
    kept: dict[str, Row] = {}
    total = 0
    for total, row in enumerate(rows, 1):
        kept.setdefault(row.values["requirement_id"], row)
    return list(kept.values()), total - len(kept)


def _unattached(rows: list[Row]) -> int:
    """Rows left without an opportunity, except contact evidence."""
    return sum(
        row.values["opportunity_id"] is None and row.values.get("field") not in CONTACTS
        for row in rows
    )


def _record_rows(
    record: dict,
    release: date,
    unattached: Counter,
    repeated: Counter,
    unused_dates: Counter,
) -> list[Row]:
    state_abb = record["state_abb"]
    file = f"{state_abb}.json"
    if state_abb == "US":
        rows = [
            Row("federal_caps", file, where, item | {"source_url": page["source_url"]})
            for page, _, item, where in _items(record, "federal_caps")
        ]
        rules, repeated["US"] = _drop_repeats(_requirement_rows(record, file))
        return rows + rules
    opportunities = _opportunity_rows(record, file)
    unused_dates[state_abb] = _add_dates(record, opportunities, release)
    rules, repeated[state_abb] = _drop_repeats(_requirement_rows(record, file))
    linked = rules + list(_evidence_rows(record, file))
    unattached[state_abb] = _unattached(linked)
    return [_state_row(record, file, opportunities), *opportunities, *linked]


# Database and files


def _insert(conn: duckdb.DuckDBPyConnection, row: Row) -> None:
    columns = ", ".join(row.values)
    marks = ", ".join("?" for _ in row.values)
    try:
        conn.execute(
            f"INSERT INTO {row.table} ({columns}) VALUES ({marks})",
            [_clean(value) for value in row.values.values()],
        )
    except (duckdb.Error, OverflowError):
        raise BuildError("rejected_value", row.file, row.location) from None


def _write_file(conn: duckdb.DuckDBPyConnection, table: str, path: Path) -> None:
    order = f"ORDER BY {_ORDER[table]} ASC NULLS LAST"
    if path.suffix == ".parquet":
        conn.sql(f"SELECT * FROM {table} {order}").write_parquet(str(path))
        return
    columns = "*"
    if table == "opportunities":
        joined = "array_to_string(eligible_applicants, '|')"
        columns = f"* REPLACE ({joined} AS eligible_applicants)"
    conn.sql(f"SELECT {columns} FROM {table} {order}").write_csv(str(path), header=True)


def _check_destination(path: Path) -> None:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise OSError("destination is not a regular file")


def _write_all(conn: duckdb.DuckDBPyConnection, output_dir: Path) -> None:
    """Write everything to a temporary directory first, then move it into place."""
    output = output_dir.resolve()
    name = output.name
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output.parent, prefix=".build-") as tmp:
            paths = [Path(tmp, f"{t}.{x}") for t in _ORDER for x in ("parquet", "csv")]
            for path in paths:
                name = path.name
                _write_file(conn, path.stem, path)
            name = output.name
            output.mkdir(exist_ok=True)
            for path in paths:
                name = path.name
                _check_destination(output / name)
            for path in paths:
                name = path.name
                path.replace(output / name)
    except (OSError, duckdb.Error):
        raise BuildError("write_failed", name, str(output)) from None


def build(
    input_dir: Path, output_dir: Path, release_date: date
) -> dict[str, dict[str, int]]:
    """Build the ten table files and return the counts to report."""
    unattached: Counter[str] = Counter()
    repeated: Counter[str] = Counter()
    unused_dates: Counter[str] = Counter()
    records = _load_all(input_dir)
    rows = [
        row
        for r in records
        for row in _record_rows(r, release_date, unattached, repeated, unused_dates)
    ]
    # One thread keeps the written bytes independent of the machine.
    with duckdb.connect(":memory:", config={"threads": 1}) as conn:
        create_tables(conn)
        for row in rows:
            _insert(conn, row)
        _write_all(conn, output_dir)
    counts = Counter(row.table for row in rows)
    return {
        "rows": {table: counts[table] for table in _ORDER},
        "unattached": {k: v for k, v in unattached.items() if v},
        "repeated_requirements": {k: v for k, v in repeated.items() if v},
        "unused_date_quotes": {k: v for k, v in unused_dates.items() if v},
    }
