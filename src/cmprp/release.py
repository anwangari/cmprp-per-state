"""Release stage: publish a built release that passes the gate."""

import fcntl
import json
import os
import shutil
import stat
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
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


def is_regular(path: Path) -> bool:
    """A file itself, not a link to one."""
    return os.path.lexists(path) and stat.S_ISREG(path.lstat().st_mode)


def _is_folder(path: Path) -> bool:
    return os.path.lexists(path) and stat.S_ISDIR(path.lstat().st_mode)


def digests(folder: Path) -> dict[str, dict[str, Any]]:
    """SHA-256 and size of every file but the manifest, which cannot hold its own."""
    found = {}
    for path in sorted(folder.iterdir()):
        if path.name != MANIFEST and is_regular(path):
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
    # DuckDB reads [ and * as a pattern, and writes through files with other names.
    with (
        tempfile.TemporaryDirectory() as tmp,
        duckdb.connect(":memory:", config={"threads": 1}) as conn,  # as the build
    ):
        copy = shutil.copyfile(folder / name, Path(tmp, "old.parquet"))
        conn.read_parquet(str(copy)).create("opportunities")
        conn.execute(
            "UPDATE opportunities SET review_status = 'auto_passed' "
            "WHERE review_status IS NULL"
        )
        for suffix in ("parquet", "csv"):
            new = Path(tmp, f"opportunities.{suffix}")
            write_table(conn, "opportunities", new)
            shutil.copyfile(new, folder / new.name)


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


def _is_release(folder: Path) -> bool:
    """A real folder with nothing but regular files of a release, or a part of them:
    this program may delete it. No link is followed."""
    known = {*BUILT_FILES, *RELEASE_FILES, ".gitkeep"}
    return _is_folder(folder) and all(
        path.name in known and is_regular(path) for path in folder.iterdir()
    )


def _remove(folder: Path) -> None:
    """Delete the files of a release one by one. Any other file stays, and with it the
    folder: that is an OSError."""
    for name in (*BUILT_FILES, *RELEASE_FILES, ".gitkeep"):
        if is_regular(folder / name):
            (folder / name).unlink()
    folder.rmdir()


def _identity(folder: Path) -> tuple[int, int]:
    """Tells a folder from any other, or a link, that took its name."""
    found = folder.lstat()
    return found.st_dev, found.st_ino


def _remove_work(work: Path) -> None:
    for name in ("new", "old"):
        if _is_folder(work / name):
            _remove(work / name)
    work.rmdir()


def _remove_own(work: Path, own: tuple[int, int]) -> None:
    if _identity(work) != own:
        raise FileNotFoundError
    _remove_work(work)


def _check(work: Path, output: Path) -> None:
    """Stop, before anything is changed, at whatever this program did not make."""
    if os.path.lexists(output) and not _is_release(output):
        raise ReleaseError("output_is_no_release", output.name)
    if os.path.lexists(work) and not (
        _is_folder(work)
        and all(p.name in ("new", "old") and _is_release(p) for p in work.iterdir())
    ):
        raise ReleaseError("cannot_repair", work.name)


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
    _remove_work(work)
    return result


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

    try:
        output = _real_place(output)
        if source.resolve() in output.parents:
            raise ReleaseError("output_inside_release", output.name)
        work = output.parent / f".{output.name}.release"
        with _lock(output.parent):
            _check(work, output)
            repaired = _repair(work, output)
            done = {"repaired": repaired} if repaired else {}
            r = load(source)
            result = judge(r)
            if not result["passed"]:
                return {"published": False, **done, **result}
            new = work / "new"
            work.mkdir()  # fails when anything is there
            own = _identity(work)
            try:
                new.mkdir()
                checked = _identity(new)
                _fill(new, source, r)
                result = judge(load(new))
                if (_identity(work), _identity(new)) != (own, checked):
                    raise FileNotFoundError  # another program took the place
                if result["passed"]:
                    _swap(work, output)
            except ReleaseError:
                raise  # `work` holds the old folder; the next run puts it back
            except BaseException:
                with suppress(OSError):  # the next run tries again
                    _remove_own(work, own)
                raise
            try:
                _remove_own(work, own)
            except OSError:  # too late to go back, and nothing unknown is deleted
                done["left_over"] = work.name
            return {"published": result["passed"], **done, **result}
    except (OSError, duckdb.Error):
        raise ReleaseError("write_failed", output.name) from None


def _real_place(output: Path) -> Path:
    """Without links in the folders above it. The last name stays: a link there would
    be replaced, not what it points to, so `_check` refuses it."""
    if output.name in ("", ".."):
        return output.resolve()
    return output.parent.resolve() / output.name
