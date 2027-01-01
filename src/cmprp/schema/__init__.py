"""Schema contract: extraction JSON Schema and DuckDB tables."""

import json
from pathlib import Path

import duckdb

from .ddl import KEYS, Column, generate_ddl, read_columns

__all__ = [
    "KEYS",
    "Column",
    "create_tables",
    "load_columns",
    "load_extraction_schema",
    "load_state_file_schema",
]

_DIR = Path(__file__).parent
_DICTIONARY = _DIR / "DATA_DICTIONARY.md"
if not _DICTIONARY.is_file():
    _DICTIONARY = _DIR.resolve().parents[2] / "docs" / _DICTIONARY.name


def load_extraction_schema() -> dict:
    return json.loads((_DIR / "extraction.schema.json").read_text())


def load_state_file_schema() -> dict:
    return json.loads((_DIR / "state_file.schema.json").read_text())


def load_columns() -> dict[str, dict[str, Column]]:
    """The dictionary's columns by table, with their types and fixed lists."""
    return read_columns(_DICTIONARY.read_text(encoding="utf-8"))


def create_tables(conn: duckdb.DuckDBPyConnection) -> None:
    """Create the five tables. Safe to run more than once."""
    conn.execute(generate_ddl(_DICTIONARY.read_text(encoding="utf-8")))
