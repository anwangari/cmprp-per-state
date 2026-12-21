"""Schema contract: extraction JSON Schema and DuckDB tables."""

import json
from pathlib import Path

import duckdb

_DIR = Path(__file__).parent


def load_extraction_schema() -> dict:
    return json.loads((_DIR / "extraction.schema.json").read_text())


def create_tables(conn: duckdb.DuckDBPyConnection) -> None:
    """Create the five tables. Safe to run more than once."""
    conn.execute((_DIR / "tables.sql").read_text())
