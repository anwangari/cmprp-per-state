# ADR-010: v1.1: add an MCP server that reads the released Parquet files

- **Status:** Proposed
- **Date:** 2026-12-15

## Why

AI agents could query the dataset with tools, without a database. It is the most valuable piece of Option B ([ADR-001](0001-release-pipeline-not-data-service.md)).

## Trade-off

Something to run when people use it. Revisit after v1.0 is published.

## Turned down

- A FastAPI REST API: needs hosting.
- Nothing: no agent access.
