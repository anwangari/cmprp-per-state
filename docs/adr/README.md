# Architecture decisions

What was decided, why, what it costs and what was turned down. Don't rewrite an accepted ADR; supersede it with a new one.

| ADR | Decision | Status |
|---|---|---|
| [ADR-001](0001-release-pipeline-not-data-service.md) | Build a release pipeline (Option A), not an always-on data service (Option B) | Accepted |
| [ADR-002](0002-weekly-refresh-monthly-doi.md) | Refresh weekly; mint a DOI only on a monthly release | Accepted |
| [ADR-003](0003-duckdb-and-parquet.md) | Use DuckDB and Parquet instead of Postgres | Accepted |
| [ADR-004](0004-publish-from-a-fresh-repo.md) | Publish from a fresh repo, not by making the earlier private one public | Accepted |
| [ADR-005](0005-quality-gate-blocks-publishing.md) | A quality gate blocks publishing when any check fails | Accepted |
| [ADR-006](0006-verbatim-evidence-quotes.md) | Every funding amount and date needs a verbatim evidence quote from the source page | Accepted; narrowed by ADR-011 |
| [ADR-007](0007-contacts-from-cms-handbook.md) | Contacts come only from the CMS handbook, with shared program mailboxes only | Superseded by [ADR-011](0011-data-dictionary-is-source-of-truth.md) |
| [ADR-008](0008-mit-code-cc-by-data.md) | License the code MIT and the data CC BY 4.0 | Accepted |
| [ADR-009](0009-frictionless-datapackage.md) | Describe the files with a Frictionless `datapackage.json` and version the schema | Accepted |
| [ADR-010](0010-mcp-server-over-parquet.md) | v1.1: add an MCP server that reads the released Parquet files | Proposed |
| [ADR-011](0011-data-dictionary-is-source-of-truth.md) | The data dictionary is the source of truth | Accepted |
| [ADR-012](0012-memory-manager-for-parallel-runs.md) | Memory manager for parallel agent runs | Accepted; partly superseded by ADR-014 |
| [ADR-013](0013-autonomous-execution-loop.md) | Autonomous execution loop | Accepted |
| [ADR-014](0014-memrun-guard-auto-resume.md) | memrun guard resumes on its own; halts only on failure | Accepted |
| [ADR-015](0015-private-repo-for-working-data.md) | Keep weekly working data in a private companion repo | Proposed |
