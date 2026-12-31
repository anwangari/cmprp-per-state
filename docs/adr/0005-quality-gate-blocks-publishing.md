# ADR-005: A quality gate blocks publishing when any check fails

- **Status:** Accepted
- **Narrowed by:** [SPEC §6](../SPEC.md#6-quality-gate). Volume checks only warn when the page changed; a state that loses opportunities with no change on its page always blocks the release
- **Date:** 2026-12-15

## Why

A public dataset loses trust the first time it publishes something wrong. Rule: never publish anything worse than last week.

## Trade-off

A flaky check can hold back a week's refresh. Small-state volume checks warn instead of failing, to limit this.

## Turned down

- Publish everything and fix later: errors reach users first.
