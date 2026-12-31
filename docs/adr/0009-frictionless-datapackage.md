# ADR-009: Describe the files with a Frictionless `datapackage.json` and version the schema

- **Status:** Accepted
- **Date:** 2026-12-15

## Why

A standard description lets tools and data catalogs read the dataset without custom code, and a versioned schema tells users when a change will break their code.

## Trade-off

One more file to keep in step with the tables. A validation step in CI keeps it honest.

## Turned down

- A README table only: not machine-readable.
