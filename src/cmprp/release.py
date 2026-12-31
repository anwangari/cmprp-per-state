"""Release stage: publish a built release that passes the gate."""

import fcntl
import json
import os
import shutil
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any

import duckdb

from .build import write_table
from .changes import AUTHOR
from .schema import KEYS, Column, load_columns

if TYPE_CHECKING:  # the gate checks the two files made here, so it imports this module
    from .gate import Release

SCHEMA_VERSION = "0.1"  # as in the first line of the data dictionary
MANIFEST, PACKAGE = "manifest.json", "datapackage.json"
RELEASE_FILES = (MANIFEST, PACKAGE)
BUILT_FILES = (
    *(f"{table}.{suffix}" for table in KEYS for suffix in ("parquet", "csv")),
    *("changes.csv", "feed.xml"),
)
_FIELD_TYPES = {
    "VARCHAR": "string",
    "VARCHAR[]": "array",
    "DATE": "date",
    "DECIMAL(14,2)": "number",
    "INTEGER": "integer",
    "BOOLEAN": "boolean",
}
_LINKS = {
    "opportunities": {"state_abb": "states"},
    "requirements": {"opportunity_id": "opportunities"},
    "evidence": {"opportunity_id": "opportunities"},
}


class ReleaseError(Exception):
    """Nothing was published. Names the kind of problem and the file or folder."""

    def __init__(self, kind: str, file: str) -> None:
        super().__init__(f"{kind}: {file}")
        self.kind, self.file = kind, file


class ReleaseBusy(Exception):
    """Another release is publishing beside this one."""


# The two files


def _dump(data: dict) -> bytes:
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode()


def digests(folder: Path) -> dict[str, dict[str, Any]]:
    """SHA-256 and size of every file but the manifest, which cannot hold its own."""
    found = {}
    for path in sorted(folder.iterdir()):
        if path.name != MANIFEST and path.is_file():
            data = path.read_bytes()
            found[path.name] = {
                "sha256": sha256(data).hexdigest(),
                "bytes": len(data),
            }
    return found


def manifest(r: "Release", files: dict[str, dict[str, Any]]) -> bytes:
    """What the release was made from. States that kept old data can add a model or
    setting. `settings_sha256` covers the prompt, answer schema, models and checks:
    no state file holds a hash of the prompt alone."""
    records = r.inputs.values()
    models = {page["extracted_by"] for record in records for page in record["pages"]}
    settings = {
        record["extracted_from"]["setting"]
        for record in records
        if "extracted_from" in record
    }
    states = r.tables["states"]
    failed = {row["state_abb"] for row in states if row["fetch_status"] == "failed"}
    return _dump(
        {
            "release_date": r.day.isoformat(),
            "schema_version": SCHEMA_VERSION,
            "models": sorted(models),
            "settings_sha256": sorted(settings),
            "inputs_sha256": r.input_hashes,
            "rows": {table: len(r.tables[table]) for table in KEYS},
            "accuracy": r.report["overall"]["score"],
            "failed_states": sorted(failed),
            "files": files,
        }
    )


def _field(name: str, column: Column, is_csv: bool) -> dict[str, Any]:
    kind, more = column.kind, {}
    if kind == "VARCHAR[]" and is_csv:  # the build joins the items with "|"
        item = f"({'|'.join(column.values)})"
        kind, more = "VARCHAR", {"constraints": {"pattern": rf"{item}(\|{item})*"}}
    elif column.values:
        more = {"constraints": {"enum": column.values}}
        if kind == "VARCHAR[]":  # `arrayItem`: Frictionless has no other form for it
            more = {"arrayItem": {"type": "string", **more}}
    field = {"name": name, "type": _FIELD_TYPES[kind], "description": column.meaning}
    return field | more


def _resource(table: str, columns: dict[str, Column], suffix: str) -> dict[str, Any]:
    is_csv = suffix == "csv"
    end = "" if is_csv else "-parquet"
    schema: dict[str, Any] = {
        "fields": [_field(name, column, is_csv) for name, column in columns.items()]
    }
    if KEYS[table]:
        schema["primaryKey"] = [KEYS[table]]
    if table in _LINKS:
        schema["foreignKeys"] = [
            {"fields": [name], "reference": {"resource": other + end, "fields": [name]}}
            for name, other in _LINKS[table].items()
        ]
    return {
        "name": table + end,
        "type": "table",
        "path": f"{table}.{suffix}",
        "format": suffix,
        "mediatype": "text/csv" if is_csv else "application/vnd.apache.parquet",
        **({"encoding": "utf-8"} if is_csv else {}),
        "schema": schema,
    }


def datapackage(schema: dict[str, dict[str, Column]]) -> bytes:
    """The Frictionless description of the tables (ADR-009)."""
    return _dump(
        {
            "$schema": "https://datapackage.org/profiles/2.0/datapackage.json",
            "name": "cmprp-open-dataset",
            "title": AUTHOR,
            "schema_version": SCHEMA_VERSION,
            "licenses": [
                {
                    "name": "CC-BY-4.0",
                    "path": "https://creativecommons.org/licenses/by/4.0/",
                }
            ],
            "resources": [
                _resource(table, columns, suffix)
                for table, columns in schema.items()
                for suffix in ("csv", "parquet")
            ],
        }
    )


# The new folder


def _pass_grants(folder: Path) -> None:
    """The gate passed: every grant without a review status gets `auto_passed`."""
    name = "opportunities.parquet"
    with (
        tempfile.TemporaryDirectory() as tmp,  # DuckDB reads [ and * as a pattern
        duckdb.connect(":memory:", config={"threads": 1}) as conn,  # as the build
    ):
        copy = shutil.copyfile(folder / name, Path(tmp, name))
        conn.read_parquet(str(copy)).create("opportunities")
        conn.execute(
            "UPDATE opportunities SET review_status = 'auto_passed' "
            "WHERE review_status IS NULL"
        )
        for suffix in ("parquet", "csv"):
            write_table(conn, "opportunities", folder / f"opportunities.{suffix}")


def _fill(folder: Path, source: Path, r: "Release") -> None:
    for name in BUILT_FILES:
        shutil.copyfile(source / name, folder / name)
    _pass_grants(folder)
    (folder / PACKAGE).write_bytes(datapackage(load_columns()))
    (folder / MANIFEST).write_bytes(manifest(r, digests(folder)))


# Replacing the published folder. `work` stands beside it and holds `new`, the folder to
# publish, and during the swap `old`, the one it replaces. Where these three are says
# how far a swap came, also after a kill.


@contextmanager
def _lock(parent: Path) -> Iterator[None]:
    """One release at a time. The lock ends with the process and leaves no file."""
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ReleaseBusy from None
        yield
    finally:
        os.close(fd)


def _repair(work: Path, output: Path) -> str | None:
    """Clean up after a run that was killed. Returns what was done."""
    if not work.exists():
        return None
    new, old = work / "new", work / "old"
    result = "removed_unfinished"
    if old.exists():
        if new.exists() == output.exists():  # no kill leaves this: a person must look
            raise ReleaseError("cannot_repair", work.name)
        result = "removed_replaced"
        if new.exists():
            old.rename(output)
            result = "restored_old"
    shutil.rmtree(work)
    return result


def _check_output(output: Path) -> None:
    """Replacing removes the whole folder, so it may hold only a release."""
    if output.exists():
        known = {*BUILT_FILES, *RELEASE_FILES, ".gitkeep"}
        if not output.is_dir() or {path.name for path in output.iterdir()} - known:
            raise ReleaseError("output_is_no_release", output.name)


def _swap(work: Path, output: Path) -> None:
    """Two renames, undone when anything stops them."""
    new, old = work / "new", work / "old"
    try:
        if output.exists():
            output.rename(old)
        new.rename(output)
    except BaseException:
        try:
            if not new.exists():
                output.rename(new)
            if old.exists():
                old.rename(output)
        except (OSError, KeyboardInterrupt):
            raise ReleaseError("output_incomplete", work.name) from None
        raise


def release(
    source: Path, output: Path, load: Callable[[Path], "Release"]
) -> dict[str, Any]:
    """Publish `source` as `output` when the gate passes it, as built and as published.

    `load` reads a release folder for the gate. Returns the gate's result and whether
    the release was published.
    """
    from .gate import judge

    output = output.resolve()
    work = output.parent / f".{output.name}.release"
    try:
        with _lock(output.parent):
            repaired = _repair(work, output)
            _check_output(output)
            done = {"repaired": repaired} if repaired else {}
            r = load(source)
            result = judge(r)
            if not result["passed"]:
                return {"published": False, **done, **result}
            keep = False
            try:
                (work / "new").mkdir(parents=True)
                _fill(work / "new", source, r)
                result = judge(load(work / "new"))
                if result["passed"]:
                    _swap(work, output)
                return {"published": result["passed"], **done, **result}
            except ReleaseError:
                keep = True  # it holds the old folder; the next run puts it back
                raise
            finally:
                if not keep:
                    shutil.rmtree(work, ignore_errors=True)
    except (OSError, duckdb.Error):
        raise ReleaseError("write_failed", output.name) from None
