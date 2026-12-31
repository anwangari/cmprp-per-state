# B05 state fixtures

All nine drafts await individual approval. Each link opens the current answer.

| State | What the saved sources support |
|---|---|
| [AZ](AZ/expected.json) | Rolling applications by email until the funds run out. The state checks them and forwards them to CMS. No award amount. The grant section shows only in a browser. The rule on electronic applications is for facility licences. The linked PDFs are not saved. |
| [KY](KY/expected.json) | Rolling, year-round applications. No endpoints or visible submission mailbox. The linked handbook is the federal CMS handbook (November 2025). |
| [IL](IL/expected.json) | One FY2026 staff development notice, two training purposes. The program page states a yearly cycle. Individual notices set deadlines. No award amount or application portal URL in the text. |
| [IN](IN/expected.json) | Three annual windows, March 1–April 30, July 1–August 31 and November 1–December 31. Email both worksheets during a window. |
| [OH](OH/expected.json) | The PDF states at least annual solicitation, 60-day cycles, a budget spreadsheet and conditional support letters. No calendar endpoints. The program page the PDF links to is gone (404), so the PDF is the only source. |
| [WV](WV/expected.json) | The oversight index links to the grant page. It lists a form, handbook, FAQ and budget spreadsheet. Individual, joint and outside-agency applications have distinct ranges. Committee recommendations are excluded. Quarterly limits do not establish application windows. Email is one of two permitted methods. |
| [VA](VA/expected.json) | Funded projects and historical awards only. No application opportunity. |
| [TN](TN/expected.json) | How to Apply returned HTTP 4xx then succeeded. The RFA has a 2026-09-25 deadline and online submission. Its caps differ by topic ($6,000 per home yearly, $18,000 over three years, or $6,000 one time), so `funding_max` is null and each cap is a `budget_rule`. The program page lists a separate air equipment application capped at $3,000 per facility including shipping. The RFA overview is intermittently refused (HTTP 4xx) and downloaded on a later try. |
| [MO](MO/expected.json) | Applications due 2026-04-01. Funding runs 2026-07-01 through 2027-06-30. No stated recurrence or award amount. |

The KY handbook's rules are federal (`scope = federal`, B18), so they are not in
KY's expected answers. Its state contact table (PDF pages 21-23) is removed:
it names staff, and ADR-011 forbids copying contacts from the CMS handbook.

The TN and WV application PDFs require the approved form, budget spreadsheet
and support letters for applicants other than nursing homes. Each PDF is
stored under its own state. No successful page moved. Only AZ required browser
rendering: its `page.html` is the plain page, without the grant section, and
`rendered.html` is the source of `text.txt`. B03 offline tests cover redirects
and JavaScript rendering.

## Which grant a rule or quote belongs to

`opportunity_indexes` lists 0-based positions in that answer's `opportunities`.
Use `[]` for a rule on every grant or on CMP funds in general, and for agency
contact quotes. A quote for a grant field lists every grant it supports. When a
state has one grant, rules on applying for it get `[0]`.

## Source order and provenance

Read the state root first, then the directories listed in its `meta.json`
under `sources`, in lexical order. Each directory holds one B03 snapshot
or failure record. Match a quote within one `text.txt` after collapsing
whitespace. Never join files. Use one `<ST>/expected.json` and one prediction
`<ST>.json` per state. Repeated amount evidence follows opportunity order.

All requests were made on 2026-12-21 UTC, except KY / handbook and
TN / overview on 2026-12-30, and AZ on 2026-12-31. Source links open metadata with
requested and final URLs, redactions and any original text digest. Successful
requests ended at the requested URL. No source is unresolved. Any future
unresolved source blocks the baseline.

| Source | UTC | B03 | Final text SHA-256 |
|---|---|---|---|
| [AZ](AZ/meta.json) | 12:30:54.272779 (12-31) | browser | e7d373b90c9e9708833a9b98e9a15e768c99ee4704d7804602677889ed584cfc |
| [IL](IL/meta.json) | 23:38:19.142752 | http | cde31a98deedb952efc27f7cafa9186dd78a8553535c7561731ed86541c3a7e6 |
| [IL / evaluation](IL/sources/evaluation/meta.json) | 23:38:47.015465 | http | 0991f9b6a8a8e9e03e580c7c95d76f37e9f99e9e1ad77d234a0c2841e4070abc |
| [IL / portal](IL/sources/portal/meta.json) | 23:38:45.670773 | http | db8b9e02fc978433df35db1cd5bff5a52b45dddd827311f67566f915ba243dec |
| [IL / program](IL/sources/program/meta.json) | 23:44:44.437187 | http | 945ed1ef277db3d75affedbddb2db90b9b5e8680af754971fa3d92c17b00a35a |
| [IN](IN/meta.json) | 23:38:20.194579 | http | 636b3a923066072ef552f5b8f1ae7eebe78475722a37a30f0df488cbe90a8ba7 |
| [KY](KY/meta.json) | 23:38:22.273677 | http | e23637810eb61a5d23e79f8d65c06dfeb2eda8e27d737fde579d2cbd566ab523 |
| [KY / handbook](KY/sources/handbook/meta.json) | 22:12:52.165539 (12-30) | pdf | 6a306f55dd1cdb238255021d5cf3ad127e7febc3f997dceacf128063cf986716 |
| [MO](MO/meta.json) | 23:38:23.405937 | http | 18d849347786ebbd0fbad018b7d1291570c518e51f1298f82e72926245af522d |
| [OH](OH/meta.json) | 23:38:24.645145 | pdf | fa84a24a425c374b2b7b8891a26e5e7ea7ae7f91070a5310d1480256a858c4cb |
| [TN](TN/meta.json) | 23:38:41.674883 | http | 5a78bf4ba4b5bc3cbe19371b668d6b026e8918b0b051faa36548fd1d622050fc |
| [TN / form](TN/sources/form/meta.json) | 23:38:44.171004 | pdf | 886275cf16b3867ca009fd3966b99758b6d946d736178801f40c246bb7962da0 |
| [TN / overview](TN/sources/overview/meta.json) | 22:14:42.511720 (12-30) | pdf | 01d971ba4bf9375177893b22b1180e114104e976a286f5aafe05c3d15f60249e |
| [TN / program](TN/sources/program/meta.json) | 23:38:42.822052 | http | aac2f5ab2ae7bc0f5e32d362d0e365baf59bcbd768277e3fe25ff4325744f2f0 |
| [VA](VA/meta.json) | 23:38:29.331036 | http | cc3648a75172c3f45ca9996f42ac8327337666aa495ecdbcdfafeb8eb88db9a5 |
| [WV](WV/meta.json) | 23:38:30.778474 | http | 5785d6c2ad9f5c5cc9482608e37135cea99581789c69b4586e694fa279c91c7b |
| [WV / form](WV/sources/form/meta.json) | 23:38:48.450438 | pdf | 886275cf16b3867ca009fd3966b99758b6d946d736178801f40c246bb7962da0 |
| [WV / index](WV/sources/index/meta.json) | 23:38:31.867780 | http | ceb80ffcfd57f6e18125046541f7c67d86d1f59071cb64144700f8ccfbce6317 |

## Add a QA case

1. Reproduce the error for a selected state. Under ADR-012 run
   `uv run cmprp fetch URL` outside tests. Record failures in
   `meta.json.fetch_error` and on #5. Try an official alternative.
   Keep the last good snapshot. Resolve every failed request before approval.
2. Stage any existing fixture outside the fixture tree. For a new destination
   use `copy_snapshot_to_fixture(snapshot, "ST", fixtures_dir=FIXTURES_DIR / "states")`
   from `cmprp.fetch.snapshot` with the actual state code. Repeating the
   copy raises `FileExistsError`. Copy linked sources under `sources` by slug.
   List those slugs in the primary metadata, including unresolved sources.
3. Inspect raw HTML, hidden attributes, rendered DOM, PDF text, annotations,
   document metadata, links and extracted text. Remove staff names, personal
   mailboxes, direct lines and local paths. Record changes in `meta.json.redacted`.
   Replay B03 extraction from the sanitized PDF or HTML, preferring
   `rendered.html` for browser results. Save UTF-8 text. If changed, preserve
   the old digest as `original_text_sha256`. Set `sha256` to the saved text digest.
4. Draft only from saved text. Set `approved` to false. Cite each amount,
   contact and application endpoint separately. Include window context in
   `intake_type` evidence and the supporting passage for each requirement.
   Add the regression to `tests/test_eval.py`. Run `uv run pytest -q`.
5. Post each source's URLs, fetch time, method, digest, gaps and expected
   answers for operator review on #5. Only explicit approval of the current
   answers permits true. Corrections reset approval. Record decisions per state.
6. Run `uv run cmprp eval --predictions DIR --report report.json`.
   Only after all nine complete approvals may the operator workflow use
   `--write-baseline`. A failed or incomplete source blocks the baseline.
