# ADR-003: Use DuckDB and Parquet instead of Postgres

- **Status:** Accepted
- **Date:** 2026-12-15

## Why

DuckDB runs inside the Python process: no server, nothing to host, and it runs inside a GitHub Action. It reads and writes Parquet directly, and the rules can be written in SQL.

## Trade-off

Only one writer at a time and no live queries. Fine here: one pipeline writes once a week.

## Turned down

- Postgres in a CI service container: works, but is rebuilt every run for no gain.
- Plain pandas: no SQL.
