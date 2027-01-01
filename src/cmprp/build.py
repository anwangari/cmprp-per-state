"""Build stage: load one JSON file per state and write the tables and changes."""

import json
import math
import shutil
import tempfile
from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, NamedTuple

import duckdb
from jsonschema import Draft202012Validator

from .changes import KINDS, Tables, find_changes, last_changed, to_csv, to_feed
from .dates import DATE_FIELDS, grant_dates, read_quote
from .ids import OldGrant, OldRule, RuleKey, match_grants, match_rules, normalize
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


class Previous(NamedTuple):
    """The last release's grants and rules, by state code."""

    grants: dict[str, list[OldGrant]]
    rules: dict[str, list[OldRule]]
    tables: Tables | None  # None: first release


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
    for name in ("quote_verified", "source_urls"):
        for key, values in (page.get(name) or {}).items():
            if key == "state":  # one address for all contact fields
                continue
            if len(values) != len(extraction[key]):
                raise BuildError(f"{name}_length", file, f"{base}.{name}.{key}")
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


def load_state_file(path: Path) -> dict:
    """One checked state file. Raises BuildError."""
    return _load(path, load_state_file_schema(), load_extraction_schema())


def _load_all(input_dir: Path) -> list[dict]:
    if not input_dir.is_dir():
        raise BuildError("input_missing", str(input_dir), "$")
    paths = sorted(input_dir.glob("*.json"))
    if not any(path.stem != "US" for path in paths):
        raise BuildError("no_state_file", str(input_dir), "$")
    schemas = load_state_file_schema(), load_extraction_schema()
    return [_load(path, *schemas) for path in paths]


# The last release


def _load_table(conn: duckdb.DuckDBPyConnection, table: str, source: Path) -> None:
    """Insert one Parquet file whose columns and types are exactly the table's."""
    conn.read_parquet(str(source)).create_view("source")
    expected, found = (
        sorted(column[:2] for column in conn.execute(f"DESCRIBE {name}").fetchall())
        for name in (table, "source")
    )
    if found != expected:
        raise BuildError("previous_invalid", source.name, "$")
    conn.execute(f"INSERT INTO {table} BY NAME FROM source")


def _load_release(conn: duckdb.DuckDBPyConnection, folder: Path) -> None:
    create_tables(conn)
    with tempfile.TemporaryDirectory() as tmp:
        for table in _ORDER:
            name = f"{table}.parquet"
            try:
                # DuckDB would read [ and * in the user's own path as a pattern.
                copy = Path(shutil.copyfile(folder / name, Path(tmp, name)))
                _load_table(conn, table, copy)
            except duckdb.ConstraintException:
                raise BuildError("previous_invalid", name, "$") from None
            except (OSError, duckdb.Error):
                raise BuildError("previous_unreadable", name, "$") from None


def _check_filled(rows: list[tuple], table: str) -> None:
    if any(value is None or not str(value).strip() for row in rows for value in row):
        raise BuildError("previous_invalid", f"{table}.parquet", "$")


def _by_id(conn: duckdb.DuckDBPyConnection, table: str, key: str) -> dict[str, dict]:
    found = conn.table(table)
    rows = [dict(zip(found.columns, row, strict=True)) for row in found.fetchall()]
    return {row[key]: row for row in rows}


def _read_tables(conn: duckdb.DuckDBPyConnection) -> Tables:
    """The rows to compare, as stored. Of `states`, only the names are read."""
    names = conn.execute("SELECT state_abb, state_name FROM states").fetchall()
    return Tables(
        _by_id(conn, "opportunities", "opportunity_id"),
        _by_id(conn, "requirements", "requirement_id"),
        dict(names),
    )


def _load_previous(folder: Path | None) -> Previous:
    """Read the whole last release, so a damaged one never resets an ID."""
    if folder is None:
        return Previous({}, {}, None)
    with duckdb.connect(":memory:") as conn:
        _load_release(conn, folder)
        grants = conn.execute(
            "SELECT state_abb, opportunity_id, title, first_seen, source_url, "
            "review_status FROM opportunities"
        ).fetchall()
        rules = conn.execute(
            "SELECT state_abb, requirement_id, coalesce(opportunity_id, state_abb), "
            "kind, requirement, evidence_quote FROM requirements"
        ).fetchall()
        _check_filled([row[:4] for row in grants], "opportunities")
        _check_filled([row[:5] for row in rules], "requirements")
        for table in ("requirements", "evidence"):
            orphans = (
                f"FROM {table} WHERE opportunity_id IS NOT NULL AND opportunity_id "
                "NOT IN (SELECT opportunity_id FROM opportunities)"
            )
            if conn.execute(orphans).fetchone():
                raise BuildError("previous_invalid", f"{table}.parquet", "$")
        previous = Previous({}, {}, _read_tables(conn))
    for state_abb, *grant in grants:
        previous.grants.setdefault(state_abb, []).append(OldGrant(*grant))
    for state_abb, key, owner, kind, text, quote in rules:
        rule = OldRule(key, RuleKey(owner, kind, text), quote)
        previous.rules.setdefault(state_abb, []).append(rule)
    return previous


def read_release(folder: Path) -> Tables:
    """The parts of a release to compare a later one with. Raises BuildError."""
    return _load_previous(folder).tables


# The attach rule


def attach(page: dict, item: dict, ids: dict[str, str]) -> list[str | None]:
    """IDs of the grants on the same page that an item names, or one null."""
    grants = page["extraction"]["opportunities"]
    # The schema accepts 0.0 as an integer.
    titles = [grants[int(index)]["title"] for index in item["opportunity_indexes"]]
    return [ids[title] for title in titles] or [None]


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


def _source_url(page: dict, key: str, index: int) -> str:
    urls = page.get("source_urls")
    return urls[key][index] if urls else page["source_url"]


def _opportunity_rows(record: dict, file: str) -> list[Row]:
    rows: list[Row] = []
    seen: set[str] = set()
    for page, i, item, where in _items(record, "opportunities"):
        title = normalize(item["title"])
        if not title:
            raise BuildError("blank_title", file, f"{where}.title")
        if title in seen:
            raise BuildError("duplicate_opportunity", file, f"{where}.title")
        seen.add(title)
        stated = item["funding_max"] is not None
        values = item | {
            "state_abb": record["state_abb"],
            "state_name": record["state_name"],
            "funding_source": "state_stated" if stated else None,
            "source_url": _source_url(page, "opportunities", i),
            "last_checked": record["last_checked"],
            "extracted_by": page["extracted_by"],
        }
        rows.append(Row("opportunities", file, where, values))
    return rows


def _add_ids(
    state_abb: str, rows: list[Row], old: list[OldGrant], release: date
) -> dict[str, int]:
    """Fill the ID columns. Returns how many grants are kept, new and flagged."""
    grants = {row.values["title"]: row.values["source_url"] for row in rows}
    found = match_grants(state_abb, grants, old, release)
    for row in rows:
        row.values.update(found[row.values["title"]]._asdict())
    kept = {g.opportunity_id for g in found.values()} & {g.opportunity_id for g in old}
    flagged = sum(grant.review_status == "flagged" for grant in found.values())
    return {"kept": len(kept), "new": len(rows) - len(kept), "flagged": flagged}


def _add_dates(
    record: dict, opportunities: list[Row], ids: dict[str, str], release: date
) -> int:
    """Fill the date columns and status. Returns how many date quotes went unused."""
    readings = {row.values["opportunity_id"]: [] for row in opportunities}
    quotes = []  # the columns each date quote speaks for
    for page, i, item, _ in _items(record, "evidence"):
        if item["field"] not in DATE_FIELDS:
            continue
        verified = _verified(page, "evidence", i)
        reading = read_quote(item["field"], item["quote"]) if verified else None
        columns = set()
        for owner in filter(None, attach(page, item, ids)):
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


def _requirement_rows(record: dict, file: str, ids: dict[str, str]) -> Iterator[Row]:
    state_abb = record["state_abb"]
    for page, i, item, where in _items(record, "requirements"):
        if not normalize(item["requirement"]):
            raise BuildError("blank_requirement", file, f"{where}.requirement")
        for owner in attach(page, item, ids):
            values = _columns(item) | {
                "opportunity_id": owner,
                "state_abb": state_abb,
                "scope": "federal" if state_abb == "US" else "state",
                "quote_verified": _verified(page, "requirements", i),
                "source_url": _source_url(page, "requirements", i),
            }
            yield Row("requirements", file, where, values)


def _evidence_rows(record: dict, file: str, ids: dict[str, str]) -> Iterator[Row]:
    for page, i, item, where in _items(record, "evidence"):
        for owner in attach(page, item, ids):
            values = _columns(item) | {
                "opportunity_id": owner,
                "quote_verified": _verified(page, "evidence", i),
                "source_url": _source_url(page, "evidence", i),
            }
            yield Row("evidence", file, where, values)


def _state_row(record: dict, file: str, opportunities: list[Row]) -> Row:
    values = {k: v for k, v in record.items() if k not in ("pages", "extracted_from")}
    values["opportunity_count"] = len(opportunities)
    values["open_count"] = sum(row.values["status"] == "open" for row in opportunities)
    for page in record["pages"]:
        found = {k: _clean(v) for k, v in page["extraction"]["state"].items()}
        agency = found.pop("agency")
        values["agency"] = values.get("agency") or agency
        if "contact_source_url" not in values and any(found.values()):
            url = (page.get("source_urls") or {}).get("state")
            values |= found | {"contact_source_url": url or page["source_url"]}
    return Row("states", file, "$", values)


def _preference(row: Row) -> tuple:
    """Orders repeats of one rule by content, so page order never matters."""
    verified = [True, False, None].index(row.values["quote_verified"])
    return verified, row.values["source_url"], row.values["evidence_quote"]


def _rules(
    record: dict, file: str, ids: dict[str, str], old: list[OldRule]
) -> tuple[list[Row], int]:
    """One row per rule with its ID, and how many repeats were dropped."""
    kept: dict[RuleKey, Row] = {}
    quotes = defaultdict(set)  # with those of dropped repeats
    total = 0
    for total, row in enumerate(_requirement_rows(record, file, ids), 1):
        values = row.values
        owner = values["opportunity_id"] or values["state_abb"]
        key = RuleKey(owner, values["kind"], values["requirement"])
        kept[key] = min(kept.get(key, row), row, key=_preference)
        quotes[key].add(values["evidence_quote"])
    for key, requirement_id in match_rules(quotes, old).items():
        kept[key].values["requirement_id"] = requirement_id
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
    previous: Previous,
    grant_ids: dict[str, dict[str, int]],
    unattached: Counter,
    repeated: Counter,
    unused_dates: Counter,
) -> list[Row]:
    state_abb = record["state_abb"]
    file = f"{state_abb}.json"
    old_rules = previous.rules.get(state_abb, [])
    if state_abb == "US":
        rows = [
            Row("federal_caps", file, where, item | {"source_url": page["source_url"]})
            for page, _, item, where in _items(record, "federal_caps")
        ]
        rules, repeated["US"] = _rules(record, file, {}, old_rules)
        return rows + rules
    opportunities = _opportunity_rows(record, file)
    old_grants = previous.grants.get(state_abb, [])
    grant_ids[state_abb] = _add_ids(state_abb, opportunities, old_grants, release)
    ids = {row.values["title"]: row.values["opportunity_id"] for row in opportunities}
    unused_dates[state_abb] = _add_dates(record, opportunities, ids, release)
    rules, repeated[state_abb] = _rules(record, file, ids, old_rules)
    linked = rules + list(_evidence_rows(record, file, ids))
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


def _set_last_changed(conn: duckdb.DuckDBPyConnection, days: dict[str, date]) -> None:
    for key, day in days.items():
        conn.execute(
            "UPDATE opportunities SET last_changed = ? WHERE opportunity_id = ?",
            [day, key],
        )


def _write_file(
    conn: duckdb.DuckDBPyConnection, texts: dict[str, str], path: Path
) -> None:
    """Write one of the ready-made texts, else the table the file is named after."""
    if path.name in texts:
        path.write_bytes(texts[path.name].encode())
        return
    write_table(conn, path.stem, path)


def write_table(conn: duckdb.DuckDBPyConnection, table: str, path: Path) -> None:
    """Write one table as Parquet or CSV, by the path's suffix."""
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


def _put_back(files: list[str], work: Path, output: Path) -> None:
    """Undo the moves. A file still in `work` was never moved."""
    failed = []
    for file in files:
        try:
            if (work / file).exists():
                continue
            earlier = work / "old" / file
            if earlier.exists():
                earlier.replace(output / file)
            else:
                (output / file).unlink(missing_ok=True)
        except (OSError, KeyboardInterrupt):  # still put the other files back
            failed.append(file)
    if failed:
        raise BuildError("output_incomplete", failed[0], work.name)


def _remove_created(folders: list[Path]) -> None:
    """Remove the folders this build made, innermost first, unless others use them."""
    for folder in folders:
        if folder.exists():
            if any(folder.iterdir()):
                return
            folder.rmdir()


def _write_all(
    conn: duckdb.DuckDBPyConnection, texts: dict[str, str], output_dir: Path
) -> None:
    """Write everything to a temporary folder, then move it into place.

    On any failure the output is put back as it was. If that fails too, the
    temporary folder stays, with the earlier files in `old`.
    A process killed outright during the moves can leave old and new files mixed.
    """
    output = output_dir.resolve()
    files = [f"{t}.{x}" for t in _ORDER for x in ("parquet", "csv")] + list(texts)
    name, work, created = output.name, None, []
    keep = done = False
    try:
        try:
            created = [f for f in (output, *output.parents) if not f.exists()]
            output.parent.mkdir(parents=True, exist_ok=True)
            work = Path(tempfile.mkdtemp(dir=output.parent, prefix=".build-"))
            for name in files:
                _write_file(conn, texts, work / name)
            name = output.name
            output.mkdir(exist_ok=True)
            (work / "old").mkdir()
            for name in files:
                _check_destination(output / name)
                if (output / name).exists():
                    shutil.copy2(output / name, work / "old" / name)
            try:
                for name in files:
                    (work / name).replace(output / name)
            except BaseException:
                keep = True
                _put_back(files, work, output)
                keep = False
                raise
            done = True
        finally:
            if work and not keep:
                shutil.rmtree(work, ignore_errors=True)
            if not done and not keep:
                _remove_created(created)
    except (OSError, duckdb.Error):
        raise BuildError("write_failed", name, str(output)) from None


def build(
    input_dir: Path, output_dir: Path, release_date: date, previous_dir: Path | None
) -> dict[str, dict]:
    """Build the tables, `changes.csv` and `feed.xml`. Returns the counts to report.

    `previous_dir` holds the last release's Parquet files. None: first release.
    """
    grant_ids: dict[str, dict[str, int]] = {}
    unattached: Counter[str] = Counter()
    repeated: Counter[str] = Counter()
    unused_dates: Counter[str] = Counter()
    records = _load_all(input_dir)
    previous = _load_previous(previous_dir)
    rows = [
        row
        for r in records
        for row in _record_rows(
            r, release_date, previous, grant_ids, unattached, repeated, unused_dates
        )
    ]
    # One thread keeps the written bytes independent of the machine.
    with duckdb.connect(":memory:", config={"threads": 1}) as conn:
        create_tables(conn)
        for row in rows:
            _insert(conn, row)
        old, new = previous.tables, _read_tables(conn)
        changes = find_changes(old, new, release_date)
        _set_last_changed(conn, last_changed(old, new, changes, release_date))
        texts = {
            "changes.csv": to_csv(changes),
            "feed.xml": to_feed(old, new, changes, release_date),
        }
        _write_all(conn, texts, output_dir)
    counts = Counter(row.table for row in rows)
    kinds = Counter(change.change for change in changes)
    return {
        "rows": {table: counts[table] for table in _ORDER},
        "changes": {kind: kinds[kind] for kind in KINDS},
        "grant_ids": {k: v for k, v in grant_ids.items() if any(v.values())},
        "unattached": {k: v for k, v in unattached.items() if v},
        "repeated_requirements": {k: v for k, v in repeated.items() if v},
        "unused_date_quotes": {k: v for k, v in unused_dates.items() if v},
    }
