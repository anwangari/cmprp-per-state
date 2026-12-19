# Backlog

Draft list for GitHub issues. Each row becomes one issue titled `B## Title`. The PM grooms it into `docs/task_template.md` before work starts. Once filed, the GitHub issue is the source of truth and this file is not updated.

Built from scratch against `docs/SPEC.md`; nothing is copied from the old private repo.

**Needs:** issues that must be closed first. **DD:** `docs/DATA_DICTIONARY.md`. **Operator:** needs the user's approval or input.

## Stage 1: Foundation (one at a time)

| ID | Title | Label | Needs | Goal |
|---|---|---|---|---|
| B01 | Python project and CI | build | | `uv` project with pytest and ruff; a GitHub Action runs both on every PR. Layout: `src/cmprp/` with one module per stage (`fetch`, `extract`, `evidence`, `build`, `gate`, `release`, `config`) behind one CLI (`cmprp fetch|extract|build|gate|release|eval`); `prompts/`, `config/`, `sources.yaml`, `tests/fixtures/`, `tools/memrun/`, `data/latest/`. Split a module only past ~300 lines. |
| B02 | Import earlier decisions | build | | ADR-001 to ADR-010 in `docs/adr/` with an index, project reasons only, copied from the project tracker by the orchestrator. ADR-007 marked superseded by ADR-011. |
| B03 | Page fetcher | fetch | B01 | One URL in, clean text out: HTML, JS-rendered pages and linked PDFs, with the final URL, hash and a saved snapshot for fixtures (F1). Polite: user agent, timeouts, retries. No LLM. |
| B04 | Schema contract | build | B01 | JSON Schema for LLM output and DuckDB tables, both matching the DD, with vocabularies checked against the CMS handbook. **Operator:** approve. |
| B05 | Test states, expected answers and scorer | extract | B03, B04 | Snapshots and expected answers for 8 test states, including awkward ones (rolling intake, PDF-only, no public page); an `eval` command scores extraction output against them. Every error QA finds later is added as a fixture. **Operator:** pick the states and approve the answers. |
| B26 | Memory manager for parallel runs | build | B01 | `memrun` per ADR-012: memory admission, high-run queue, tracker, freeze-first guard, exit code 75, flock in heavy CLI steps, Claude Code hook. Merge before Stage 2 runs builders in parallel. |

## Stage 2: Build (lanes run in parallel)

### Lane A: Fetch

| ID | Title | Label | Needs | Goal |
|---|---|---|---|---|
| B06 | State registry | fetch | B03, B04 | `sources.yaml` built from official state and CMS pages: 51 rows (50 states and DC) with page URL and `has_public_page`; every URL checked; ND handled as email-only. **Operator:** approve the list. |
| B07 | Weekly fetch, hash and skip | fetch | B06 | Every registry source fetched with B03; only the main text (no menus, headers, footers) goes to the LLM; unchanged pages skip the LLM; a failure keeps the last good data and marks the state failed (F1, F6). |
| B08 | Keep state between weekly runs | fetch | B07 | An ADR and code for where last week's hashes and extracted JSON live, since Actions runners start empty. **Operator:** approve the ADR. |

### Lane B: Extract

| ID | Title | Label | Needs | Goal |
|---|---|---|---|---|
| B09 | LLM client and role config | extract | B04 | Any OpenAI-compatible provider (F2); one structured-output call per page, fixed prompt and schema first and page text last for caching; cheap model first, fallback only when the schema or quote check fails; model set per role (`extract`, `handbook`) plus a fallback, from config; one client; cost cap; `extracted_by` recorded. |
| B10 | Extract opportunities with evidence | extract | B05, B09 | Prompts written fresh; output validated against the schema (F3); `null` when a value isn't stated; every stated amount, date and contact has a quote checked word for word against the page (F4), after one shared normalization (whitespace, Unicode, hyphenation, PDF ligatures) and no fuzzy matching; made-up quotes rejected; eval score reported. |
| B11 | Extract rules and contacts | extract | B10 | `requirements` rows and the agency contacts in `states`, each checked against the page; named people filtered out. |
| B12 | Compare providers | extract | B10, B11 | Several models run at once on the test states; a report of accuracy, cost and speed for each. **Operator:** API keys, then pick the model and fallback. |

### Lane C: Build

| ID | Title | Label | Needs | Goal |
|---|---|---|---|---|
| B13 | Build the tables | build | B04 | Per-state JSON loaded into DuckDB and written as Parquet and CSV for all five tables. |
| B14 | Dates and status | build | B13 | Derived dates per `intake_type`, `*_date_basis`, and the DD's status rule, tested on boundary days. **Operator:** approve how dates are derived. |
| B15 | Stable IDs | build | B13 | The DD's ID rule: a reworded title keeps its ID and unclear matches are flagged. Propose the same for `requirement_id`, which also hashes LLM wording. **Operator:** approve that proposal. |
| B16 | Changes file and feed | build | B15 | `changes.csv` and an Atom `feed.xml` listing new, closed and modified opportunities. |
| B17 | Quality gate | build | B11, B14, B15, B18 | Publishing stops on any `docs/SPEC.md` gate check (coverage, schema, evidence, dates, amounts, drops, eval), on a personal contact, or on a row older than 7 days that isn't a marked failure (F8). Row-count swings with a changed page only warn. |

### Lane D: Federal

| ID | Title | Label | Needs | Goal |
|---|---|---|---|---|
| B18 | Federal caps and rules | extract | B04, B09, B13 | `federal_caps` and `scope = federal` rules from the CMS handbook and memo QSO-25-26-NH; fallback caps fill `funding_max` as `federal_default`. |

## Stage 3: Release

| ID | Title | Label | Needs | Goal |
|---|---|---|---|---|
| B19 | Package the release | release | B16, B17, B18 | `data/latest/` with `manifest.json` (run date, model, prompt version, row counts, file hashes) and a valid `datapackage.json`. |
| B20 | Weekly workflow | release | B08, B12, B19 | Monday run from fetch to `data/latest/`; a failed gate opens an issue. **Operator:** repository secrets and spending limit. |
| B21 | First full run | release | B20 | All sources run; each `[REVIEW]` state checked by hand and logged in `docs/REVIEW_LOG.md`; quality score recorded. **Operator:** approve the first publish. |
| B22 | README and licenses | release | B21 | README as the dataset's front page, with limits and quality score; `LICENSE-DATA` (CC BY 4.0); `CITATION.cff`. **Operator:** ORCID iD. |
| B23 | Dataset site | release | B21 | One GitHub Pages page: downloads, a state table, this week's changes, feed link. |
| B24 | Monthly release and DOI | release | B22 | First-Monday GitHub Release, archived by Zenodo. The first one waits for four weekly runs in a row to pass the gate (v1.0 done). **Operator:** connect Zenodo and approve the first one. |
| B25 | Usage log | release | B24 | Weekly row in `data/metrics.csv` from Zenodo and GitHub, kept because GitHub drops traffic after 14 days. |

## Later (v2.0)

MCP server, live query API, county programs, daily refresh, funded projects, past cycles, funding calculator, email alerts.
