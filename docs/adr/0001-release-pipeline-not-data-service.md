# ADR-001: Build a release pipeline (Option A), not an always-on data service (Option B)

- **Status:** Accepted
- **Date:** 2026-12-15

## Why

The dataset needs a DOI by February 2027 and must stay online after that. Option A has no server or database to pay for or keep alive, and every release is a citable snapshot.

## Trade-off

No live API: people download files, and the data is up to a week old.

## Turned down

- Option B: Airflow, Postgres, FastAPI and an MCP server. It brings hosting costs and ongoing upkeep, and is tight to finish by February.
