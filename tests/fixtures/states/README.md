# State fixtures

One folder per test state: `page.html` or `page.pdf`, `text.txt`, `meta.json` (copied from a fetch snapshot) and `expected.json`.

`expected.json` = `{"approved": false, "expected": {...}}`. `expected` follows `extraction.schema.json`. Only the operator sets `approved` to `true`.

## Add a fixture for a QA-found error

1. Fetch once, outside tests: `uv run cmprp fetch <official URL> --snapshot-dir <scratch dir>`.
2. Copy the snapshot (never overwrites; the name is the state code):
   `copy_snapshot_to_fixture(snapshot, "<ST>", fixtures_dir=FIXTURES_DIR / "states")`.
3. Redact staff names, personal emails and direct lines in the raw page, including HTML attributes and PDF metadata. Regenerate `text.txt` and record the edits in `meta.json` under `redacted`. If the text changed, preserve its original digest in `original_text_sha256`. Set `sha256` to the digest of the final UTF-8 text.
4. Write `expected.json` from `text.txt` only. Unstated values are `null`. Each stated amount, date and contact gets an `evidence` entry whose `quote` is verbatim in `text.txt` (whitespace collapsed). Set `"approved": false`.
5. Operator replies `approve <ST>` or lists corrections; then set `"approved": true`.
6. Rerun: `uv run cmprp eval --predictions <dir> [--report PATH]`. `--write-baseline` needs every fixture approved.

A failed fetch is a fixture too: `meta.json` holds `fetch_error`, `text.txt` is empty, `expected` is all null with empty lists (MI, LA).

## Scorer rules

Opportunities match by normalized `title`. Unmatched = extra or missing, both errors. Amounts and contacts (`funding_min`, `funding_max`, `application_contact`, `contact_email`, `contact_phone`, `mailing_address`, `contact_page_url`) score 0 without a predicted `evidence` quote found in `text.txt`. `requirements` match by normalized `requirement` text.

Each stated amount or contact consumes one matching evidence entry containing its value. For a cap-only award, cite the cap separately for the zero minimum. Give each opening and deadline its own date quote. The scorer compares date tokens and accepts the surrounding window text. A requirement quote must include its reference passage. State pages must return an empty `federal_caps` list.

Only `--write-baseline` may write `baseline.json`. Empty sets, missing answers, missing text and pending approvals block the write.
