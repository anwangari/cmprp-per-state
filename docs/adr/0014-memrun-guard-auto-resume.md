# ADR-014: memrun guard resumes on its own; halts only on failure

- **Status:** Accepted (operator decision on PR #28)
- **Date:** 2026-12-21
- **Supersedes:** ADR-012, Guard section steps 2–4 only (the rest of ADR-012 stands)

## Context

ADR-012's guard paused all admissions after any freeze or kill until the operator resumed. Its design also implied that a successor guard would finish a half-done action. Three review rounds showed that this crash-recovery logic kept producing new edge cases.

## Decision

1. **Normal emergency.** Freeze the culprit. Once the freeze is confirmed (`cgroup.events` shows `frozen 1`), write a report. If MemAvailable recovers to `admit_min_gb`, thaw the run. Admissions resume through the normal memory check. No operator action.
2. **Kill path.** If memory stays below `kill_floor_gb` for `grace_seconds` after the confirmed freeze: send SIGTERM, then thaw (the signal lands on thaw), then `cgroup.kill` after `grace_seconds`. Record `killed` only after delivery succeeds.
3. **Guard lifetime.** The memrun call that holds the guard keeps guarding after its own command ends, until its action completes.
4. **Halt.** Halt for the operator only on the unexpected: the guard died mid-action (leftover `guard.json` with a free lock), an unconfirmed freeze, a failed signal or kill, or an unreadable memory sample or state. A halt writes `.memrun/paused` and `.memrun/reports/guard-halted.md`, then releases the guard lock. There is no automatic recovery.
5. **Operator steps after a halt:**
   1. Read the report.
   2. Thaw (`echo 0 > …/cgroup.freeze`) or end (`echo 1 > …/cgroup.kill`) the named run.
   3. Delete `.memrun/guard.json` and `.memrun/paused`.

## Consequences

- Less recovery code.
- Routine spikes need nobody.
- Rare double failures need the operator.
- The memrun call that holds the guard can return later than its command.
