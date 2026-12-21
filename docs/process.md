# Process

How work moves between agents. Read `AGENTS.md` first.

Tasks are GitHub issues on `anwangari/cmprp-per-state`. The operator is the user.

## Orchestrator

The main session is the orchestrator. It assigns each role to an agent with its `docs/roles/` file, and does no role work itself.

## Seeding the backlog

File issues only when the operator says so. Then file one per row of `docs/backlog.md`, with its label and Needs in the body, and create any missing labels. Groom each issue when it is picked, not when it is filed.

## Providers

Any role can run on any provider. Two rules:

- **The Reviewer runs on a different provider from the builder.** If only one provider is available, use a fresh session and say so on the issue.
- **Record who did what** in an issue comment: `Builder: <provider/model>`, `Reviewer: <provider/model>`, number of fix rounds. This shows which provider does well at which work.

| Provider | How the orchestrator runs it |
|---|---|
| Claude Code | A subagent working in the issue's worktree |
| Codex | `codex exec` (below) |

```bash
# Build: edits files in the worktree only
codex exec -C ../cmprp-b12 -s workspace-write - < prompt.md

# Review: changes nothing
codex exec -C ../cmprp-b12 -s read-only - < review-prompt.md
```

The prompt holds the role file's path, the full issue text and, for a review, the base branch and test results. Assume Codex has no network or write access to Git: the orchestrator commits, pushes, opens the PR and posts its output.

To add a provider, add a row here and test it on one small issue first.

## Working in parallel

- One issue, one branch, one worktree: `git worktree add ../cmprp-b12 -b b12-short-title`. Remove it after the merge.
- At most two builders at once, both started through `memrun` (ADR-012). Until B26 is merged, one.
- Run issues together only if their Needs are closed and they are in different lanes of the backlog.
- A shared file (the schema, config, `pyproject.toml`) changes in one issue at a time. Merge it before other lanes continue.
- Before merging the second of two parallel PRs, update its branch from `main` and rerun the tests.

## Memory

Every agent run starts through `memrun` (ADR-012), with `--no-wait`.

- `75`: not admitted, nothing ran. Queue it and pick other work.
- `137`: killed by the guard. New runs are paused; the issue has the report. Wait for the operator.
- Never bypass `memrun` or raise its thresholds to get a run started.

## Labels

| Label | Meaning |
|---|---|
| `fetch` | Registry, fetching, rendering, snapshots |
| `extract` | Prompts, LLM client, evidence checks |
| `build` | DuckDB tables, dates, status, IDs, diff, quality gate |
| `release` | Packaging, workflows, site, DOI |
| `BLOCKED_HUMAN` | Waiting on the operator; the issue says what is needed and what resumes it |
| `HUMAN_ATTENTION` | The operator should check something later |

## Lifecycle

1. Pick the next open issue whose Needs are closed.
2. PM grooms it.
3. Classify anything that needs the operator (see Decision rights). Only Tier 2 is labelled `BLOCKED_HUMAN`; continue with independent issues.
4. Data Engineer builds it: one PR, `Closes #<n>`.
5. The Reviewer, on another provider, reviews it.
6. On FAIL, it goes back to the builder (see Review convergence).
7. When the review passes, the orchestrator merges.

## Decision rights

| Tier | Who decides | Covers | What happens |
|---|---|---|---|
| 0 | Orchestrator | Review triage, fix strategy, design within an accepted ADR, defaults where an ADR is silent, simplifying a design | Post a `Decision:` comment the operator can overturn, and continue |
| 1 | Default now, operator approves at the gate | The items in "The operator approves" that concern content: schema, expected answers, test states, vocabulary | Build fully on the proposed default. Downstream work may build on it. Only the merge or publish waits |
| 2 | Operator, hard stop | Secrets and credentials, spending limits, content only the operator has, edits to the data dictionary, first publish and DOI | Only work that depends on the item waits |

Before labelling anything `BLOCKED_HUMAN`, classify it. Only Tier 2 gets `BLOCKED_HUMAN`.

## Review convergence

- The Reviewer labels each finding blocker, major or minor (definitions in `docs/roles/reviewer.md`). Only blocker and major fail a PR.
- Round 2+ reviews only the fix commits and regressions. A new finding must be in changed lines or be a blocker.
- Minor and out-of-scope findings become follow-up issues. They never block a merge.
- If fixes keep adding recovery or hardening code, the orchestrator simplifies the design (Tier 0) instead.
- After round 3, the builder moves up one model tier for one round. Then merge with follow-ups if no blocker remains. Only an unresolved blocker reaches the operator, with a recommendation, via the queue.
- Use `docs/templates/review_prompt.md` for every review.

## Operator queue

One pinned issue titled "Operator queue" holds every Tier 1 and Tier 2 item, each with its default and a one-word reply. Update it in place. The operator gets one notice when it changes, never a repeat per loop tick.

When only Tier 2 items remain, the orchestrator posts the digest once, schedules a quiet check, and stops.

## The operator approves

- Changes to `docs/DATA_DICTIONARY.md` or the schema.
- The expected answers for the test states.
- New ADRs.
- The model used for the weekly run, and its spending limit.
- The first publish, and the first release that creates a DOI.

## Saving tokens

- **Self-contained issues.** The PM links the exact spec and dictionary sections an issue needs; builders read the issue and those links, not every doc.
- **Tests first.** The builder writes tests from the acceptance criteria before the code.
- **Model by tier.** Each provider maps the same three ordered tiers to its own model IDs in configuration; role docs never name a model.
  - Tier 1 (cheapest capable): grooming and mechanical edits.
  - Tier 2 (default builder): most building.
  - Tier 3 (strongest): systems and concurrency issues (process control, locks, workflows), and the first escalation after round 3.
  - Reviewer: a provider different from the builder.
  - QA: the operator dropped the separate QA agent (2026-12-21). The Reviewer covers it; data spot-checks go in the review prompt.
  - The `Builder:`/`Reviewer:` comments show which provider/model did the work.

## Rules

- Never skip grooming.
- Never invent credentials, data, quotes or expected answers.
- Never loosen a check or edit an expected answer to make a test pass.
- Builders never close issues or review their own work. Reviewers never fix code.
- A blocked issue stops only the issues that need it.

## Stopping

Stop when the goal is met or only Tier 2 items remain, with the Operator queue up to date. Then summarize the work completed, issues closed, issues blocked, and what the operator must do.
