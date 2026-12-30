# ADR-006: Every funding amount and date needs a verbatim evidence quote from the source page

- **Status:** Accepted
- **Narrowed by:** [ADR-011](0011-data-dictionary-is-source-of-truth.md), for derived dates only
- **Date:** 2026-12-15

## Why

LLMs can produce numbers that are not on the page. Requiring a quote, and checking that it appears in the page text, rejects made-up values and lets anyone verify each figure.

## Trade-off

More tokens per call, and some true values are rejected when the page phrases them indirectly. Those go to review.

## Turned down

- Trust the model's output: no way to verify.
- A second LLM double-check: costs more, and is still unverifiable.
