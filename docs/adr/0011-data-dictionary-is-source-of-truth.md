# ADR-011: The data dictionary is the source of truth

- **Status:** Accepted
- **Date:** 2026-12-17
- **Supersedes:** ADR-007 (contacts only from the CMS handbook)
- **Narrows:** ADR-006 (evidence quotes), for derived dates only

ADR-001 to ADR-010 are on the project tracker page, not in this repo yet.

## Decision

Where the plan's steps or earlier decisions disagree with `docs/DATA_DICTIONARY.md`, the data dictionary wins.

| Topic | Now | Replaces |
|---|---|---|
| Contacts | The LLM extracts them from official state pages into `states` | `reference/state_contacts.csv`, copied from the CMS handbook (step 5) |
| Status | `open`, `upcoming`, `closed`, `unknown` | Open or closed only (steps 8, 14) |
| Dates | A `stated` date needs a verbatim quote; a `derived` date is computed by code and labelled in `*_date_basis` | Every date needs a quote (step 7, ADR-006) |
| Provenance | Published rows carry only the dictionary's columns | Page hash and prompt version on every row (step 7) |
| Federal limits table | `federal_caps` | `federal_benchmark` (step 8) |

## Consequences

- A contact value is published only if it is found word for word on an official public page. Otherwise it stays empty. Named staff are never published.
- The "51 contact rows" check becomes: `states` has 51 rows, and contact fields may be empty.
- Page hashes are still needed inside the pipeline to skip unchanged pages. They are not published as columns.
