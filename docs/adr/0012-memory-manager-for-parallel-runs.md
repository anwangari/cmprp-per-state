# ADR-012: Memory manager for parallel agent runs

- **Status:** Accepted
- **Partly superseded by:** ADR-014 (Guard steps 2–4)
- **Date:** 2026-12-19

Parallel agents share one WSL machine with a 16 GB budget. Fixed caps waste capacity, and a single global lock serializes small jobs.

## Decision

The orchestrator starts every agent run, of any provider, through `memrun`.

### Flow

1. **Classify.** Look up the run's key in the tracker. Unknown means `normal`.
2. **Admit.** A `normal` run needs at least 2 GB of MemAvailable. A `high` run needs its last recorded peak plus 2 GB, and the high lock.
3. **Launch.** The command starts in its own cgroup under one shared slice (`systemd-run --user --scope --slice=memrun.slice -p MemoryAccounting=yes`), with no memory limit.
4. **Watch.** Every 2 s, each `memrun` reads system MemAvailable and the `memory.current` of every run in `memrun.slice`.
5. **Guard.** Below the floor, act on the culprit (see below).
6. **Record.** Append peak, exit code and duration to the tracker. A peak above 6 GB marks the key `high`.

### Guard

There is no watchdog daemon. Below the floor, each `memrun` tries `flock -n .memrun/guard.lock`; only the holder acts, the rest skip that poll. When the holder exits, the kernel releases the lock and the next `memrun` takes over. With no runs, nothing watches, and nothing needs to.

The culprit is the run furthest above its expected peak. With no history, it is the run growing fastest over the last polls. A tie goes to the newest run, which loses the least work. The largest run is not the default target: it has usually done the most work.

1. Freeze the culprit (`cgroup.freeze`). It keeps its memory and work.
2. Let the other runs finish, then thaw it and let it run alone.
3. If memory stays below the floor while frozen, send SIGTERM, then SIGKILL after a grace period.
4. Mark its key `high`, stop admitting new runs, and report on the issue: run, growth, frozen or killed. The operator resumes.

### Tracker

`.memrun/runs.jsonl`, gitignored, one line per run:

```json
{"run_id":"…","key":"extract","issue":10,"role":"builder","provider":"codex",
 "cmd":"codex exec …","started":"…","ended":"…","peak_mb":5120,
 "exit":0,"class":"normal","status":"done","killed":false}
```

The key is the pipeline step (`fetch`, `render`, `extract`, `build`, `pytest`), with `issue/role` as the fallback, so what one issue learns applies to the next.

### Exit codes

| Code | Meaning |
|---|---|
| `75` | Busy (`EX_TEMPFAIL`): not admitted, nothing ran. Logged with `status: not_started` |
| `137` | Killed by the guard. Logged with `killed: true` |
| other | The command's own exit code |

`--wait` blocks until admitted; `--no-wait` returns `75` at once. The orchestrator uses `--no-wait` and moves on to other work.

### Enforcement

| Layer | Covers |
|---|---|
| `memrun` at launch | Everything in the run and its children, any provider |
| Heavy entry points in our CLI take the high lock with `fcntl.flock` | Anyone running the pipeline: agent, CI, operator |
| Claude Code PreToolUse hook blocks `codex exec`, `claude -p` and live pipeline runs not started through `memrun` | The orchestrator session |

`flock` is an OS lock, so it works for every provider. The kernel releases it when the holder exits, so it never goes stale. Lock calls use `-o` so spawned daemons don't inherit it.

### Config

`config/memory.toml`:

```toml
total_gb      = 16
admit_min_gb  = 2
high_peak_gb  = 6
kill_floor_gb = 0.5
poll_seconds  = 2
grace_seconds = 30
```

## Consequences

- Claude Code builders run as separate `claude -p` processes, like Codex. In-session subagents share the orchestrator's process and can't be measured or frozen apart from it.
- PATH shims were rejected: `uv run` puts `.venv/bin` first, so they would be bypassed.
- Requires cgroup v2 and systemd in WSL (`systemd=true` in `/etc/wsl.conf`).
- Until this is merged, at most one builder runs at a time.
