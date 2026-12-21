# ADR-013: Autonomous execution loop

- **Status:** Proposed
- **Date:** 2026-12-21

Phase 1 stalled with five items labelled `BLOCKED_HUMAN`. Only one needed the operator.

| Items | Real cause |
|---|---|
| 3 | Review rounds that never converged. The reviewer prompt had no severity bar, so every round found something new, and each fix added recovery code that the next round attacked |
| 1 | An engineering option the orchestrator could have chosen |
| 1 | Could proceed on a default; only the merge needed approval |

Each stall also called the operator into a loop that exists to run without them.

## Decision

### 1. Three decision tiers

| Tier | Who decides | Examples |
|---|---|---|
| 0 | Orchestrator, with a `Decision:` comment the operator can overturn | Review triage, fix strategy, design within an accepted ADR, defaults where an ADR is silent, simplifying a design |
| 1 | Default now, operator approves at the gate | Schema, expected answers, test states, vocabulary. Build on the default; only the merge or publish waits |
| 2 | Operator, hard stop | Secrets, spending limits, content only the operator has, dictionary edits, first publish and DOI. Only dependent work waits |

Only Tier 2 gets `BLOCKED_HUMAN`. Details in `docs/process.md`.

### 2. Review convergence

- Reviewer labels findings blocker, major or minor; only blocker and major fail a PR.
- Round 2+ reviews only fix commits and regressions.
- Minor and out-of-scope findings become follow-up issues. They never block a merge.
- If fixes keep adding recovery or hardening code, the orchestrator simplifies the design.
- If round 3 fails, raise the builder by one model tier (maximum Tier 3) for one final round. Merge only on PASS with no blocker or major finding. Send any unresolved blocker or major to the operator via the queue with a recommendation.

The prompt is `docs/templates/review_prompt.md`.

### 3. Model tiers

Three ordered tiers are mapped to each provider's model IDs in configuration, not in role docs:
- Tier 1 (cheapest capable): grooming and mechanical edits.
- Tier 2 (default builder): most building.
- Tier 3 (strongest): systems and concurrency work and the first escalation after round 3.

The Reviewer runs on a provider different from the builder. If only one provider is available, use a fresh session and say so on the issue. The Reviewer takes over all checks in `docs/roles/qa.md` when extraction or built data changes.

### 4. Operator queue

One pinned issue, "Operator queue", lists every Tier 1 and Tier 2 item with its default and a one-word reply. It is updated in place; the operator gets one notice per change, never one per loop tick.

## Consequences

- The loop keeps running past decisions the operator does not need to make. The cost is more orchestrator judgment; the `Decision:` comments make it auditable and reversible.
- A Tier 1 default may be overturned after downstream work built on it. That work is redone; the gate bounds the damage to unmerged branches.
- Review ends in a bounded number of rounds. Minor findings accumulate as follow-up issues and need grooming.
- The Reviewer must report any QA checks left undone as NOT CHECKED.
- Systems issues need explicit out-of-scope failure modes (`docs/roles/pm.md`), or "done" has no boundary.
