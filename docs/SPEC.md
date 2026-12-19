# Specification: v1.0

Schema details are in `docs/DATA_DICTIONARY.md`, which wins on any conflict (ADR-011).

## 1. Purpose

An open dataset of every state's Civil Money Penalty Reinvestment Program (CMPRP) grant. Any eligible organization can see in one place when each state opens and closes, how much it pays, who can apply, how to apply, and every rule that applies.

## 2. Users

| User | Need |
|---|---|
| Nursing facilities and long-term care operators | Which states are open now, deadlines, amounts |
| Other eligible applicants (resident councils, ombudsman programs, nonprofits, universities, QIOs) | Whether they qualify and how to apply |
| Grant writers and consultants | Rules compared across states |
| State program staff and researchers | A national view of programs and changes |

## 3. Scope

| In v1.0 | Out (v2.0) |
|---|---|
| State-level programs: 50 states and DC | County and local programs |
| Federal caps and rules from CMS | Funded projects and past cycles |
| Public agency contact details | Named staff |
| Weekly refresh, monthly DOI | Daily refresh, live API, alerts |

## 4. Outputs

| Output | Form |
|---|---|
| Tables: `opportunities`, `requirements`, `states`, `federal_caps`, `evidence` | CSV and Parquet |
| Schema | `datapackage.json`, data dictionary |
| What changed this week | `changes.csv`, Atom feed |
| Versions | Weekly release; monthly release with a DOI |
| Front door | One-page site with downloads and a state table |

## 5. Functional requirements

| # | The system must |
|---|---|
| F1 | Fetch every registered state source each week, including linked PDFs |
| F2 | Extract with any OpenAI-compatible LLM, chosen per role in config |
| F3 | Validate every answer against the extraction schema |
| F4 | Check every quote word for word against the fetched page |
| F5 | Compute IDs, dates, status and the federal fallback in code, not in the model |
| F6 | Keep last week's rows for a state whose fetch fails, and mark it failed |
| F7 | Compare with the last release and record every change |
| F8 | Publish only when the quality gate passes |
| F9 | Publish agency contacts only when shown on an official public page |

## 6. Quality gate

| Check | Blocks the release when |
|---|---|
| Coverage | Any of the 51 states is missing from `states` |
| Schema | Any row breaks a type or a fixed value list |
| Evidence | A stated date or amount has no verified quote |
| Dates | `close_date` is before `open_date` |
| Amounts | An amount exceeds the federal cap without a state quote |
| Drops | A state loses opportunities with no change on its page |
| Eval | Accuracy on the known-answer set falls below the last release |

## 7. Non-functional requirements

| Area | Target |
|---|---|
| Freshness | No row older than 7 days, except marked failures |
| Portability | Switching models is a config change only |
| Reproducibility | Every release records models, prompt version and inputs |
| Cost | Under a set LLM budget per run; no paid hosting |
| Runtime | One weekly run finishes within GitHub Actions limits |
| Privacy | No named individuals or private notes |
| License | Code MIT, data CC BY 4.0 |

## 8. Done for v1.0

- All 51 states present, with programs or marked as having none.
- Four weekly runs in a row pass the gate.
- First monthly release has a DOI.
- Data dictionary, README and site are live.
