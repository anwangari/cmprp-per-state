# Vocabulary check against the CMS handbook

Fetched live once on 2026-12-21, outside tests. Not re-fetched by CI.

| Item | URL |
|---|---|
| CMPRP program page | https://www.cms.gov/medicare/health-safety-standards/quality-safety-oversight-general-information/civil-money-penalty-reinvestment-program |
| Resources ZIP (contains `CMPRP Application Handbook_June 2026.pdf`, 24 pages) | https://www.cms.gov/files/zip/cmprp-application-resources-06-12-2026.zip |

The program page names the handbook but links only the ZIP. Page numbers below are PDF pages (the printed numbers are two-up spreads).
QSO-25-26-NH (https://www.cms.gov/files/document/qso-25-26-nh.pdf) was found in search but not read; no value below depends on it.

Handbook scope: federal rules, plus the statement on p17 "Each state manages its own CMP application process with specific timelines and procedural requirements". State intake and method vocabularies are therefore not in the handbook.

## `eligible_applicants` (handbook p4, table "Eligible Applicants")

| Value | Status | Handbook evidence |
|---|---|---|
| `nursing_facility` | SUPPORTED | "Nursing Facilities and Corporations" |
| `resident_or_family_council` | SUPPORTED | "Consumer Advocacy Organizations and Resident Representatives: Ombudsman, Resident/family councils" |
| `ombudsman_program` | SUPPORTED | same row |
| `academic_institution` | SUPPORTED | "Educational and Research Institutions" |
| `qio` | SUPPORTED | "Quality Innovation Network/Quality Improvement Organizations (QIN/QIO)" |
| `government_agency` | SUPPORTED | "State Agencies, Government Entities: State Agency (SA), State/Local/Tribal Governments" |
| `nonprofit` | UNSUPPORTED | Not an applicant category. p14 only has an application field "Organization Status (Profit vs Non-Profit)". |
| `other` | UNSUPPORTED | Catch-all; no handbook counterpart. Keep. |
| (missing) industry association | GAP | p4 lists "Industry Associations: State Healthcare and Provider Association"; no value fits except `other`. |
| (missing) commercial vendor | GAP | p4 lists "Commercial Vendors" as an eligible type; no value fits except `other`. |

## `intake_type`

All four values (`rolling`, `annual_cycle`, `recurring_windows`, `one_time`): UNSUPPORTED. The handbook sets no intake pattern. Its only timing rule is a minimum lead time (p17: standard and conference projects 90 days, multi-year 120 days before start). Values come from how states publish their programs.

## `kind`

| Value | Status | Handbook evidence |
|---|---|---|
| `eligibility` | SUPPORTED | p4 "Eligibility Requirements" (qualified and capable, no conflict of interest, no duplicate funding) |
| `allowable_use` | SUPPORTED | p7-8 "Project Categories: Allowable Uses of CMP Funds" |
| `unallowable_use` | SUPPORTED | p9-10 "Non-Allowable Uses of CMP Funds/Budget Items" |
| `required_document` | SUPPORTED | p5 "Letters of Support: Mandatory Documentation Requirement"; p19 "Application Submission Checklist" |
| `submission_rule` | SUPPORTED | p17 "Application Submission and Review Process" (lead times, submit to State Agency) |
| `budget_rule` | SUPPORTED | p7-8 "Maximum Funding" column; p18 "Application Budget Spreadsheet" |
| `reporting` | SUPPORTED | p20 "Project Reporting Requirements" |
| `other` | UNSUPPORTED | Catch-all; keep. |

## `funding_basis`

| Value | Status | Handbook evidence |
|---|---|---|
| `facility` | SUPPORTED | p7: "$6,000 per nursing home per year, per topic" |
| `project` | UNSUPPORTED | Handbook caps are per nursing home, never per project. State pages may state per-project amounts; keep. |
| `group` | UNSUPPORTED | No term. Closest: p7 "Open to multiple nursing homes"; p5 corporation/chain letters. |

## `application_method`

| Value | Status | Handbook evidence |
|---|---|---|
| `email` | UNSUPPORTED | p17 mentions email only for the State Agency forwarding to CMS (CMP-info@cms.hhs.gov), not applicant to state. |
| `online` | UNSUPPORTED | Not mentioned. |
| `mail` | UNSUPPORTED | Not mentioned. |

p17 Step 2: applicants "Submit the completed Application Form and all accompanying materials to the State Agency"; the method is each state's choice.

## `evidence.field`

All 15 values: UNSUPPORTED. They are dataset column names (`open_date`, `close_date`, `intake_type`, `funding_min`, `funding_max`, `funding_basis`, `application_method`, `application_contact`, `administering_agency`, `contact_email`, `contact_phone`, `mailing_address`, `contact_page_url`, `eligible_applicants`, `title`), not handbook terms. A test checks each is a real DD column in `opportunities` or `states`.

## `federal_caps.category` (free text, for reference)

Handbook p7-8 category names: Resident or Family Councils; Consumer Information; Training to Improve Quality of Care; Activities to Improve Quality of Life; Mental and Behavioral Health; Workforce Enhancement; Technology Projects. Maximums: $6,000 per nursing home (one-time for councils and consumer information; per year per topic or per year for the rest); $18,000 for a 3-year project; maximum duration 36 months (p4).
