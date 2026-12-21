"""Run one command under admission, watch it, record it."""

from __future__ import annotations

import os
import shlex
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from . import tracker
from .admission import Decision, admit
from .cgroups import Cgroups
from .clock import iso
from .config import MIB, Config
from .guard import Guard
from .meminfo import available_bytes
from .procs import pidfd_signal
from .state import State

BUSY = 75
KILLED = 137


class Proc(Protocol):
    def poll(self) -> int | None: ...


@dataclass
class Deps:
    state: State
    config: Config
    meminfo: Any
    cgroup_root: Any
    clock: Any
    launch: Callable[[list[str], dict[str, str]], Proc]
    signal: Callable[[int, int, Callable[[], bool]], bool]
    env: Mapping[str, str]
    new_id: Callable[[], str]


@dataclass
class Job:
    key: str
    issue: int | None
    role: str | None
    provider: str | None
    cmd: list[str]
    wait: bool


def popen(argv: list[str], env: dict[str, str]) -> Proc:
    return subprocess.Popen(argv, env=env)


def systemd_argv(run_id: str, cmd: list[str]) -> list[str]:
    return [
        "systemd-run", "--user", "--scope", "--slice=memrun.slice",
        "-p", "MemoryAccounting=yes", f"--unit=memrun-{run_id}", "--expand-environment=no", "--", *cmd,
    ]  # fmt: skip


def _record(deps: Deps, job: Job, run_id: str, cls: str, **kw: Any) -> None:
    deps.state.append(
        tracker.make_record(
            run_id=run_id, key=job.key, issue=job.issue, role=job.role,
            provider=job.provider, cmd=shlex.join(job.cmd), cls=cls, **kw,
        )
    )  # fmt: skip


def _admit(deps: Deps, job: Job, guard: Guard) -> Decision:
    while True:
        decision = admit(
            deps.state, deps.config, available_bytes(deps.meminfo), job.key
        )
        if decision.admitted:
            return _recheck(deps, guard, decision)
        if not job.wait or decision.reason == "paused":
            return decision
        deps.clock.sleep(deps.config.poll_seconds)


def _recheck(deps: Deps, guard: Guard, decision: Decision) -> Decision:
    """Last check before launch, after high.lock: a dead guard's action halts."""
    guard.preflight()
    if not deps.state.paused.exists():
        return decision
    if decision.lock_fd is not None:
        os.close(decision.lock_fd)
    return Decision(False, decision.cls, reason="paused")


def run(job: Job, deps: Deps) -> int:
    run_id = deps.new_id()
    cgroups = Cgroups(deps.cgroup_root)
    deps.state.prune_active(cgroups.gone)
    guard = Guard(deps.state, deps.config, cgroups, deps.clock, deps.signal)
    decision = _admit(deps, job, guard)
    started = deps.clock.time()
    if not decision.admitted:
        stamp = iso(started)
        _record(deps, job, run_id, decision.cls, started=stamp, ended=stamp,
                peak_mb=0, exit_code=BUSY, status="not_started", killed=False)  # fmt: skip
        return BUSY
    try:
        try:
            code = _run_admitted(job, deps, run_id, decision.cls, started, guard)
        finally:
            if decision.lock_fd is not None:
                os.close(decision.lock_fd)
        while guard.busy:  # no other process can finish this guard's action
            deps.clock.sleep(deps.config.poll_seconds)
            guard.poll(available_bytes(deps.meminfo), cgroups.scopes())
        return code
    finally:
        guard.close()


def _run_admitted(
    job: Job, deps: Deps, run_id: str, cls: str, started: float, guard: Guard
) -> int:
    deps.state.register(run_id, {
        "key": job.key, "issue": job.issue, "role": job.role,
        "provider": job.provider, "cmd": shlex.join(job.cmd), "started": started,
        "pid": os.getpid(),
    })  # fmt: skip
    try:
        env = {**os.environ, **deps.env, "MEMRUN_RUN_ID": run_id}
        proc = deps.launch(systemd_argv(run_id, job.cmd), env)
        peak = 0
        while (code := proc.poll()) is None:
            scopes = guard.cg.scopes()
            peak = max(peak, scopes.get(run_id, 0))
            guard.poll(available_bytes(deps.meminfo), scopes)
            deps.clock.sleep(deps.config.poll_seconds)
    finally:
        deps.state.unregister(run_id)
    killed = deps.state.pop_killed(run_id)
    if code < 0:
        code = 128 - code
    _record(
        deps, job, run_id, cls, started=iso(started), ended=iso(deps.clock.time()),
        peak_mb=peak // MIB, exit_code=KILLED if killed else code,
        status="killed" if killed else "done", killed=killed,
    )  # fmt: skip
    return KILLED if killed else code


def default_deps(config: Config) -> Deps:
    from pathlib import Path

    from cmprp.locks import state_dir

    from .cgroups import default_root
    from .clock import SystemClock

    return Deps(
        state=State(state_dir()), config=config, meminfo=Path("/proc/meminfo"),
        cgroup_root=default_root(), clock=SystemClock(), launch=popen,
        signal=pidfd_signal, env={}, new_id=lambda: f"{int(time.time())}{os.urandom(3).hex()}",
    )  # fmt: skip
