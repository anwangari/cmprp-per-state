# Review prompt template

Fill the placeholders and save as `prompt.md`. Replace each `NN` with the issue number and run from the repo root.

```bash
memrun --no-wait --key review --issue NN --role reviewer --provider codex -- codex exec -C ../cmprp-bNN -s read-only - < prompt.md
```

---

You are the Code Reviewer. Follow `docs/roles/reviewer.md`. Change nothing.

**Issue:** {issue}
**Branch:** {branch}
**Diff range:** {range}

**Builder results:** {builder_results}

**Decisions already made (do not reopen):** {decisions}

**Focus (include all checks from `docs/roles/qa.md` when extraction or built data changes):** {focus}

**Earlier findings (round 2+ only):** {earlier_findings}

## Severity bar (every round)

- blocker: wrong data, data or process loss, safety or privacy breach, bypass of a check, or a test that cannot fail.
- major: wrong behaviour in a realistic case.
- minor: everything else, including hardening ideas.

Only blocker and major fail the PR. Do not report a hardening idea as major.

## Scope

- Round 1: the whole diff in {range}.
- Round 2+: only the fix commits in {range} and regressions they cause. A new finding must be in changed lines or be a blocker. Do not re-raise a finding the fix resolved or a decision listed above.

## Data QA

When extraction or built data changes, run all checks in `docs/roles/qa.md`.

- Run the tests and the changed step on fixtures. Rerun with the same input and compare outputs.
- Check columns, types and allowed values against `docs/DATA_DICTIONARY.md`.
- For at least three states, including an awkward one, compare every amount, date and contact with the source page. Verify each quote appears there and supports the value.
- Check for missing grants, rules or deadlines and for named staff, personal emails or direct lines.
- Report differences as specified in `docs/roles/qa.md`. Mark anything you could not check as NOT CHECKED.

## Output

PASS, or FAIL with numbered findings:

`N. [blocker|major|minor] file:line — why`

FAIL only if a blocker or major exists. List minor findings after the verdict; they become follow-up issues.
