# Data dictionary

Working draft v0.1. The columns the published dataset will carry. This file is the source of truth for the schema ([ADR-011](adr/0011-data-dictionary-is-source-of-truth.md)).

One place to see every state's Civil Money Penalty Reinvestment Program (CMPRP) grant: who can apply, when it opens and closes, how much it pays, how to apply, and every rule the state adds on top of the federal ones.

The dataset is four tables. Each is published as CSV and Parquet.

| Table | One row per | Answers |
|---|---|---|
| `opportunities` | grant opportunity | Is it open? When does it close? How much? How do I apply? |
| `requirements` | rule (federal or state) | What are all the rules, compared across states? |
| `states` | state + DC (51 rows) | Which states have a program, and who runs it? |
| `federal_caps` | CMS funding category | What are the federal dollar limits a state falls back to? |

A fifth table, `evidence`, holds the verbatim quote behind each key fact in `opportunities`. Release files (`changes.csv`, `feed.xml`, `datapackage.json`, `manifest.json`) are generated around these tables and are not listed here.

**Filled by**: `LLM` means the model extracts it from the state page. `pipeline` means code computes it. The model never computes anything: dates, status, IDs and the federal fallback are all code, so any model can be swapped in without changing those results.

## 1. `opportunities`

| Column | Type | Filled by | Plain-English meaning |
|---|---|---|---|
| `opportunity_id` | text | pipeline | Stable ID: hash of `state_abb` + normalized `title` when first seen, then reused (see the ID rule). Not the URL, because some states move their page every year. |
| `state_abb` | text | pipeline | Two-letter state code, e.g. `KY`. |
| `state_name` | text | pipeline | Full state name. |
| `title` | text | LLM | Official name of the grant, as the state writes it. |
| `administering_agency` | text | LLM | State agency that runs the program and receives applications. Never CMS. |
| `eligible_applicants` | list of text | LLM | Who may apply, from a fixed list (see vocabularies). |
| `intake_type` | text | LLM | How the state takes applications: `rolling`, `annual_cycle`, `recurring_windows`, `one_time`. |
| `open_date` | date | pipeline | Date applications open, from the stated date or derived from `intake_type`. |
| `close_date` | date | pipeline | Date applications close, same logic. |
| `open_date_basis` | text | pipeline | `stated` (the page says it), `derived` (computed from the intake pattern) or `unknown`. |
| `close_date_basis` | text | pipeline | Same, for `close_date`. |
| `status` | text | pipeline | `open`, `upcoming`, `closed` or `unknown`, as of the release date in `manifest.json`. |
| `funding_min` | number (USD) | LLM | Smallest award stated. 0 when only a cap is given. |
| `funding_max` | number (USD) | LLM, else pipeline | Largest award. When the state states none, the pipeline fills the federal cap. |
| `funding_basis` | text | LLM | What the amount applies to: `project`, `facility` (each nursing home) or `group` (multi-facility). |
| `funding_source` | text | pipeline | `state_stated` or `federal_default`, so users know which amounts came from the state. |
| `application_method` | text | LLM | `email`, `online` or `mail`. |
| `application_contact` | text | LLM | The program mailbox, portal URL or mailing address that matches the method. Official program channels only, never a named person. |
| `source_url` | text | pipeline | The state page the facts came from. |
| `first_seen` | date | pipeline | Release in which this opportunity first appeared. |
| `last_checked` | date | pipeline | Last time the page was fetched successfully. |
| `last_changed` | date | pipeline | Last time any field above changed. |
| `extracted_by` | text | pipeline | `provider/model` that extracted the row, e.g. `gemini/<model-id>`. |
| `review_status` | text | pipeline | `auto_passed` (passed the quality gate), `flagged` or `human_verified`. |

## 2. `requirements`

All rules in one long table, so "every state that requires letters of support" is one filter. Federal rules from the CMS handbook sit here too, with `scope = federal`.

| Column | Type | Filled by | Plain-English meaning |
|---|---|---|---|
| `requirement_id` | text | pipeline | Stable ID: hash of `opportunity_id` (or `state_abb` when empty) + `kind` + `requirement` when first seen, then reused while the rule's wording or quote stays the same. |
| `opportunity_id` | text | pipeline | Opportunity the rule belongs to. Empty for federal rules, and for state rules not tied to one opportunity. |
| `state_abb` | text | pipeline | State code, or `US` for federal rules. |
| `scope` | text | pipeline | `federal` or `state`. |
| `kind` | text | LLM | Type of rule (see vocabularies). |
| `requirement` | text | LLM | The rule in one short plain sentence. |
| `evidence_quote` | text | LLM | Verbatim words from the page that state the rule. |
| `quote_verified` | boolean | pipeline | True when the quote was found word for word in the fetched page. |
| `source_url` | text | pipeline | Page or document the quote came from. |

## 3. `states`

| Column | Type | Filled by | Plain-English meaning |
|---|---|---|---|
| `state_abb` | text | registry | Two-letter code. All 50 states + DC. |
| `state_name` | text | registry | Full name. |
| `has_public_page` | boolean | registry | False when the state has no public page with CMPRP information. A CMPRP section on a wider page counts as public. |
| `program_page_url` | text | registry | Main program page. |
| `agency` | text | LLM | Agency that runs the program, as named on its page. |
| `contact_email` | text | LLM | The agency's public program mailbox, e.g. a CMP or licensing office address. |
| `contact_phone` | text | LLM | The office's public phone number. |
| `mailing_address` | text | LLM | The office's public mailing address. |
| `contact_page_url` | text | LLM | The agency's own contact page, when it has one. |
| `contact_source_url` | text | pipeline | The official page where these contact details were found. |
| `contact_verified` | date | pipeline | Last release in which every contact value was found word for word on that page. |
| `opportunity_count` | integer | pipeline | Opportunities in this release. |
| `open_count` | integer | pipeline | Of those, how many are `open`. |
| `last_checked` | date | pipeline | Last successful fetch. |
| `fetch_status` | text | pipeline | `ok`, `failed` (last week's rows kept) or `no_public_page`. |

## 4. `federal_caps`

| Column | Type | Filled by | Plain-English meaning |
|---|---|---|---|
| `category` | text | LLM | CMS funding category. |
| `cap_per_facility_per_year` | number (USD) | LLM | Federal yearly limit per nursing home. |
| `multi_year_max` | number (USD) | LLM | Limit across a multi-year project. |
| `max_duration_months` | integer | LLM | Longest allowed project. |
| `source_url` | text | registry | CMS document. |

## 5. `evidence`

| Column | Type | Filled by | Plain-English meaning |
|---|---|---|---|
| `opportunity_id` | text | pipeline | Opportunity the quote supports. Empty when it supports the state's contact details. |
| `field` | text | LLM | Which column: `open_date`, `close_date`, `funding_max`, `application_contact`, etc. |
| `quote` | text | LLM | Verbatim words from the page. |
| `quote_verified` | boolean | pipeline | Found word for word in the fetched page. |
| `source_url` | text | pipeline | Where the quote came from. |

## Vocabularies (draft, confirm against the CMS handbook)

- `eligible_applicants`: `nursing_facility`, `resident_or_family_council`, `ombudsman_program`, `nonprofit`, `academic_institution`, `qio`, `government_agency`, `industry_association`, `commercial_vendor`, `other`
- `intake_type`: `rolling`, `annual_cycle`, `recurring_windows`, `one_time`
- `kind`: `eligibility`, `allowable_use`, `unallowable_use`, `required_document`, `submission_rule`, `budget_rule`, `reporting`, `other`

## Status: the rule

Checked in this order, against the release date. The first match wins.

1. `closed`: `close_date` has passed. A grant is still open on its close date.
2. `upcoming`: `open_date` is in the future.
3. `open`: `open_date` has arrived, or `intake_type` is `rolling`.
4. `unknown`: anything else.

## Opportunity IDs: the rule

The title is extracted by a model, so its wording can shift between runs. Before assigning an ID, the pipeline matches each opportunity to the same state's opportunities in the last release. A match keeps its existing `opportunity_id` and `first_seen`. A new ID is made only when nothing matches. An unclear match is `flagged` for review.

## Contact details: the rule

Agency contacts are published only when an official public page shows them, and every value keeps its source page and the date it was last verified. A contact value that is not on a public page stays empty. The old contacts spreadsheet is used only as a checklist of where to look; nothing is copied from it.

## Never published

- Named staff and personal direct lines (people change roles; the office details stay valid).
- Anything only in the old contacts file, including outreach and call notes.
- Raw page snapshots (kept in the build cache, not in releases).
- Internal health counters such as consecutive failures.
