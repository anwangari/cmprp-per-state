"""Guard: freeze the culprit below the floor, kill it if memory stays low.

A freeze ends on its own: the run thaws once MemAvailable is back to
admit_min_gb. No recovery from the guard's own crash: `guard.json` names the
action in progress, and a holder that finds it, or a frozen scope it did not
freeze, halts. So does any failure. Halted means `.memrun/paused`, a report,
guard.lock released, nothing thawed or killed: the operator acts.
"""

from __future__ import annotations

import json
import os
import signal as sig
import sys
from collections import deque
from collections.abc import Callable
from typing import Any

from cmprp.locks import try_lock

from . import tracker
from .cgroups import Cgroups
from .clock import iso
from .config import GIB, MIB, Config
from .procs import pidfd_signal
from .state import State

POLLS = 5
HALT_REPORT = "guard-halted"
Meta = dict[str, Any]
Sender = Callable[[int, int, Callable[[], bool]], bool]


class Halt(Exception):
    """Stop acting; the operator takes over."""


def choose_culprit(
    current: dict[str, int],
    meta: dict[str, Meta],
    expected: dict[str, int | None],
    history: dict[str, list[int]],
) -> str | None:
    """Rule 1: furthest above expected peak. Rule 2: fastest growth. Tie: newest."""
    if not current:
        return None
    known = [r for r in current if expected.get(r) is not None]
    if known:
        score = {r: current[r] - expected[r] for r in known}  # type: ignore[operator]
    else:
        score = {r: current[r] - (history.get(r) or [current[r]])[0] for r in current}
    return max(score, key=lambda r: (score[r], meta.get(r, {}).get("started", 0)))


class Guard:
    """One per memrun process; acts only while it holds guard.lock."""

    def __init__(
        self,
        state: State,
        cfg: Config,
        cgroups: Cgroups,
        clock: Any,
        send_signal: Sender = pidfd_signal,
    ) -> None:
        self.state, self.cfg, self.cg = state, cfg, cgroups
        self.clock, self.send = clock, send_signal
        self.lock_fd: int | None = None
        self.target: str | None = None
        self.meta: Meta = {}
        self.action = ""
        self.since: float | None = None
        self.history: dict[str, deque[int]] = {}
        self.peaks: dict[str, int] = {}

    @property
    def busy(self) -> bool:
        """An action is in progress; only this process can finish it."""
        return self.target is not None

    def close(self) -> None:
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None

    def preflight(self, scopes: dict[str, int]) -> None:
        """Before launch: an action left by a dead holder halts now."""
        if self.state.guard_left():
            self._safely(lambda: self._take(scopes))
            self.close()

    def poll(self, available: int, scopes: dict[str, int]) -> None:
        self._observe(scopes)
        low = available < self.cfg.kill_floor_gb * GIB
        if self.lock_fd is None:
            if not (low or self.state.guard_left()):
                return
            self._safely(lambda: self._take(scopes))
            if self.lock_fd is None:
                return
        if self.target:
            self._safely(lambda: self._tend(available, scopes))
        elif low and self.lock_fd is not None:
            self._safely(lambda: self._freeze(available, scopes))

    def _take(self, scopes: dict[str, int]) -> None:
        """Take guard.lock unless a halt has handed control to the operator."""
        if self.state.paused.exists():
            return
        self.lock_fd = try_lock(self.state.guard_lock)
        if self.state.paused.exists():
            self.close()
        if self.lock_fd is not None:
            self._check_leftovers(scopes)

    def _safely(self, step: Callable[[], None]) -> None:
        try:
            step()
        except Halt as err:
            self._halt(str(err))
        except Exception as err:  # noqa: BLE001 - any failure must halt, not crash
            self._halt(f"failed on {self.target}: {type(err).__name__}: {err}")

    def in_scope(self, run_id: str, pid: int) -> bool:
        """A read failure raises, so the signal counts as not delivered."""
        try:
            return pid in self.cg.procs(run_id)
        except FileNotFoundError:
            return False

    def _check_leftovers(self, scopes: dict[str, int]) -> None:
        if self.state.guard_left():
            raise Halt(f"guard interrupted while {self._leftover()}")
        frozen = [r for r in scopes if self._is_frozen(r)]
        if frozen:
            raise Halt(f"scope {', '.join(frozen)} frozen with no guard action")

    def _leftover(self) -> str:
        try:
            g = json.loads(self.state.guard_file.read_text())
            run_id = g["run_id"]
            return f"{g['action']} {run_id} (scope frozen: {self._is_frozen(run_id)})"
        except (OSError, ValueError, KeyError, TypeError) as err:
            return f"? (unreadable {self.state.guard_file.name}: {err!r})"

    def _is_frozen(self, run_id: str) -> bool:
        try:
            return self.cg.is_frozen(run_id)
        except FileNotFoundError:
            return False

    def _observe(self, scopes: dict[str, int]) -> None:
        for run_id, cur in scopes.items():
            self.history.setdefault(run_id, deque(maxlen=POLLS)).append(cur)
            self.peaks[run_id] = max(self.peaks.get(run_id, 0), cur)
        for run_id in set(self.history) - set(scopes):
            del self.history[run_id]
            self.peaks.pop(run_id, None)

    def _freeze(self, available: int, scopes: dict[str, int]) -> None:
        active = self.state.active()
        records = self.state.records()
        expected: dict[str, int | None] = {}
        for run_id in scopes:
            peak = tracker.last_done_peak(
                records, active.get(run_id, {}).get("key", "")
            )
            expected[run_id] = None if peak is None else peak * MIB
        hist = {r: list(h) for r, h in self.history.items()}
        culprit = choose_culprit(scopes, active, expected, hist)
        if culprit is None:
            return
        self._intend(culprit, "freezing")
        self.cg.freeze(culprit)
        self._tend(available, scopes)

    def _tend(self, available: int, scopes: dict[str, int]) -> None:
        run_id, now, grace = self.target, self.clock.time(), self.cfg.grace_seconds
        assert run_id is not None
        if run_id not in scopes:
            if self.cg.gone(run_id):
                self._done()
                return
            raise Halt(f"cannot read memory.current of {run_id}")
        if self.action == "terminating":
            if now - self.since >= grace:  # type: ignore[operator]
                try:
                    self.cg.kill(run_id)
                except FileNotFoundError:
                    if not self.cg.gone(run_id):
                        raise
                self._done()
            return
        if self.action == "freezing":
            if self.cg.is_frozen(run_id):
                self.action = "frozen"
                self.since = now if available < self.cfg.kill_floor_gb * GIB else None
                self._publish("frozen", available, scopes[run_id])
            elif now - self.since >= grace:  # type: ignore[operator]
                raise Halt(f"freeze of {run_id} not confirmed after {grace:g} s")
        if available >= self.cfg.admit_min_gb * GIB:
            self.cg.thaw(run_id)
            self._done()
        elif self.action == "freezing":
            return
        elif available >= self.cfg.kill_floor_gb * GIB:
            self.since = None
        elif self.since is None:
            self.since = now
        elif now - self.since >= grace:
            self._terminate(available, scopes[run_id])

    def _terminate(self, available: int, current: int) -> None:
        """SIGTERM queues while frozen; thaw only once every pid has it."""
        run_id = self.target
        assert run_id is not None
        self._intend(run_id, "terminating")
        for pid in self.cg.procs(run_id):
            if not self.send(pid, sig.SIGTERM, lambda p=pid: self.in_scope(run_id, p)):
                raise Halt(f"SIGTERM not delivered to {run_id} pid {pid}")
        self.state.mark_killed(run_id)
        self.cg.thaw(run_id)
        self._publish("killed", available, current)

    def _intend(self, run_id: str, action: str) -> None:
        """guard.json names the action before it starts."""
        if run_id != self.target:
            self.meta = self.state.active().get(run_id, {})
        self.target, self.action, self.since = run_id, action, self.clock.time()
        self.state.save_guard({"run_id": run_id, "action": action})

    def _done(self) -> None:
        self.state.clear_guard()
        self.target = None

    def _publish(self, action: str, available: int, current: int) -> None:
        """After the action took effect: report and tracker row."""
        run_id = self.target
        assert run_id is not None
        self._write_report(run_id, action, available, current)
        self._record(run_id, action == "killed", current)

    def _halt(self, reason: str) -> None:
        """Persist the halt, then let go: the operator decides what happens."""
        print(f"memrun guard halted, admissions paused: {reason}", file=sys.stderr)
        scope = self.cg.root / "memrun-<run_id>.scope"
        text = "\n".join([
            f"guard halted {iso(self.clock.time())}: {reason}",
            "operator action needed; nothing is thawed or killed automatically.",
            f"resume a frozen run: echo 0 > {scope}/cgroup.freeze",
            f"or end it: echo 1 > {scope}/cgroup.kill",
            f"then delete {self.state.guard_file} and {self.state.paused}",
        ]) + "\n"  # fmt: skip
        for step in (
            self.state.pause,
            lambda: self.state.write_report(HALT_REPORT, text),
        ):
            try:
                step()
            except OSError as err:
                print(f"memrun guard: {err}", file=sys.stderr)
        self.target = None
        self.close()

    def _record(self, run_id: str, killed: bool, current: int) -> None:
        meta = self.meta
        peak = max(self.peaks.get(run_id, 0), current)
        self.state.append(
            tracker.make_record(
                run_id=run_id, key=meta.get("key", ""), issue=meta.get("issue"),
                role=meta.get("role"), provider=meta.get("provider"),
                cmd=meta.get("cmd", ""), started=iso(meta.get("started", 0)),
                ended=iso(self.clock.time()), peak_mb=peak // MIB, exit_code=None,
                cls="high", status="guard", killed=killed,
            )
        )  # fmt: skip

    def _write_report(
        self, run_id: str, action: str, available: int, current: int
    ) -> None:
        meta = self.meta
        hist = self.history.get(run_id) or deque([current])
        lines = [
            f"run_id: {run_id}",
            f"key: {meta.get('key', '')}",
            f"issue: {meta.get('issue')}",
            f"action: {action}",
            f"MemAvailable_mb: {available // MIB}",
            f"memory.current_mb: {current // MIB}",
            f"growth_mb: {(current - hist[0]) // MIB}",
        ]
        self.state.write_report(run_id, "\n".join(lines) + "\n")
