# Review prompt template

Fill the placeholders, save as `prompt.md`, run from the repo root:

```bash
codex exec -C ../cmprp-bNN -s read-only - < prompt.md
```

---

You are the Code Reviewer. Follow `docs/roles/reviewer.md`. Change nothing.

**Issue:** {issue}
**Branch:** {branch}
**Diff range:** {range}

**Builder results:** {builder_results}

**Decisions already made (do not reopen):** {decisions}

**Focus (include data spot-checks from `docs/roles/qa.md` when extraction or data changed):** {focus}

**Earlier findings (round 2+ only):** {earlier_findings}

## Severity bar (every round)

- blocker: wrong data, data or process loss, safety or privacy breach, bypass of a check, or a test that cannot fail.
- major: wrong behaviour in a realistic case.
- minor: everything else, including hardening ideas.

Only blocker and major fail the PR. Do not report a hardening idea as major.

## Scope

- Round 1: the whole diff in {range}.
- Round 2+: only the fix commits in {range} and regressions they cause. A new finding must be in changed lines or be a blocker. Do not re-raise a finding the fix resolved or a decision listed above.

## Output

PASS, or FAIL with numbered findings:

`N. [blocker|major|minor] file:line — why`

FAIL only if a blocker or major exists. List minor findings after the verdict; they become follow-up issues.
