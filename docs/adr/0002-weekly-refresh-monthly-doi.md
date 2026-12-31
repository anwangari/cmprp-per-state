# ADR-002: Refresh weekly; mint a DOI only on a monthly release

- **Status:** Accepted
- **Date:** 2026-12-15

## Why

Deadlines change within a month, so weekly runs keep the data useful. Zenodo makes a new DOI version for every GitHub release, so weekly releases would create 52 versions a year. The README cites the concept DOI, which always points to the newest version.

## Trade-off

The latest citable version can lag the weekly data by up to a month.

## Turned down

- A DOI every week: too noisy.
- Monthly refresh only: deadlines missed.
