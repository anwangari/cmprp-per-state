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
3. If it needs the operator, label it `BLOCKED_HUMAN` and continue with independent issues.
4. Data Engineer builds it: one PR, `Closes #<n>`.
5. Data QA checks it.
6. The Reviewer, on another provider, reviews it.
7. On any FAIL, it goes back to the builder. After three failed rounds, label it `BLOCKED_HUMAN` with a summary.
8. When both pass, the orchestrator merges.

## The operator approves

- Changes to `docs/DATA_DICTIONARY.md` or the schema.
- The expected answers for the test states.
- New ADRs.
- The model used for the weekly run, and its spending limit.
- The first publish, and the first release that creates a DOI.

## Saving tokens

- **Self-contained issues.** The PM links the exact spec and dictionary sections an issue needs; builders read the issue and those links, not every doc.
- **Tests first.** The builder writes tests from the acceptance criteria before the code.
- **Model by role.** Cheaper models for PM and QA, the strongest for builder and Reviewer. The `Builder:`/`Reviewer:` comments show where cheap works.

## Rules

- Never skip grooming.
- Never invent credentials, data, quotes or expected answers.
- Never loosen a check or edit an expected answer to make a test pass.
- Builders never close issues or review their own work. Reviewers never fix code.
- A blocked issue stops only the issues that need it.

## Stopping

Stop when the goal is met or every remaining issue is `BLOCKED_HUMAN`. Then summarize the work completed, issues closed, issues blocked, and what the operator must do.
