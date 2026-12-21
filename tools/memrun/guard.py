"""Guard: freeze the culprit below the floor, kill it if memory stays low."""

from __future__ import annotations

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
from .state import GuardStateError, State

POLLS = 5
Meta = dict[str, Any]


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


Sender = Callable[[int, int, Callable[[], bool]], bool]
Hook = Callable[[str], None]


class Guard:
    """One per memrun process; acts only while it holds guard.lock.

    Write-ahead: the intended phase and deadlines go to `.memrun/guard.json`
    before any side effect. Every step is idempotent, so a new holder that
    finds any phase re-runs that phase's remaining steps.
    """

    def __init__(
        self,
        state: State,
        cfg: Config,
        cgroups: Cgroups,
        clock: Any,
        send_signal: Sender = pidfd_signal,
        step_hook: Hook | None = None,
    ) -> None:
        self.state, self.cfg, self.cg = state, cfg, cgroups
        self.clock, self.send = clock, send_signal
        self.step_hook = step_hook
        self.lock_fd: int | None = None
        self.history: dict[str, deque[int]] = {}
        self.peaks: dict[str, int] = {}

    def _step(self, name: str) -> None:
        if self.step_hook:
            self.step_hook(name)

    def _save(self, g: dict[str, Any], name: str) -> None:
        self.state.save_guard(g)
        self._step(f"saved:{name}")

    def poll(self, available: int, scopes: dict[str, int]) -> None:
        self._observe(scopes)
        low = available < self.cfg.kill_floor_gb * GIB
        try:
            pending = self.state.load_guard()
        except GuardStateError as err:
            self._state_error(err)
            return
        if self.lock_fd is None:
            if not (low or pending):
                return
            self.lock_fd = try_lock(self.state.guard_lock)
            if self.lock_fd is None:
                return
            try:
                pending = self.state.load_guard()
            except GuardStateError as err:
                self._state_error(err)
                return
        try:
            if pending:
                self._tend(pending, available, scopes)
            elif low:
                self._freeze(available, scopes)
        except OSError as err:
            print(f"memrun guard: {err}", file=sys.stderr)

    def _state_error(self, err: Exception) -> None:
        print(
            f"memrun guard: bad guard state, admissions paused: {err}", file=sys.stderr
        )
        self.state.pause()
        self.state.write_report(
            "guard-state", f"guard state unusable, not overwritten:\n{err}\n"
        )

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
        g = {"run_id": culprit, "phase": "freezing", "since": self.clock.time()}
        self._save(g, "freezing")
        self._tend(g, available, scopes)

    def _tend(self, g: dict[str, Any], available: int, scopes: dict[str, int]) -> None:
        run_id = g["run_id"]
        if run_id not in scopes:
            if self.cg.gone(run_id):
                self.state.clear_guard()
            return
        if g["phase"] == "freezing":
            self._freezing(g, available, scopes[run_id], scopes)
        elif g["phase"] == "frozen":
            self._frozen(g, available, scopes[run_id], scopes)
        else:
            self._terminating(g, available, scopes[run_id])

    def _freezing(
        self, g: dict[str, Any], available: int, current: int, scopes: dict[str, int]
    ) -> None:
        run_id, now = g["run_id"], self.clock.time()
        self.cg.freeze(run_id)
        self._step("freeze")
        if self.cg.is_frozen(run_id):
            low = available < self.cfg.kill_floor_gb * GIB
            g.update(phase="frozen", below_since=now if low else None, recorded=False)
            self._save(g, "frozen")
            self._frozen(g, available, current, scopes)
        elif now - g["since"] >= self.cfg.grace_seconds:
            self.cg.thaw(run_id)
            self.state.clear_guard()

    def _frozen(
        self, g: dict[str, Any], available: int, current: int, scopes: dict[str, int]
    ) -> None:
        run_id, now = g["run_id"], self.clock.time()
        if not g.get("recorded"):
            self._announce(g, "frozen", available, current)
        if available >= self.cfg.kill_floor_gb * GIB:
            if g["below_since"] is not None:
                g["below_since"] = None
                self._save(g, "recovered")
            if set(scopes) == {run_id}:
                self.cg.thaw(run_id)
                self._step("thaw")
                self.state.clear_guard()
        elif g["below_since"] is None:
            g["below_since"] = now
            self._save(g, "below")
        elif now - g["below_since"] >= self.cfg.grace_seconds:
            g.update(
                phase="terminating", termed_at=now, term_sent=False, recorded=False
            )
            self._save(g, "terminating")
            self._terminating(g, available, current)

    def _terminating(self, g: dict[str, Any], available: int, current: int) -> None:
        run_id, now = g["run_id"], self.clock.time()
        self.state.mark_killed(run_id)
        self._step("marked")
        self.cg.thaw(run_id)
        self._step("thaw")
        if not g["term_sent"] and self._signal(run_id, sig.SIGTERM):
            self._step("sigterm")
            g.update(term_sent=True, termed_at=now)
            self._save(g, "termed")
        if not g.get("recorded"):
            self._announce(g, "killed", available, current)
        due = g["term_sent"] and now - g["termed_at"] >= self.cfg.grace_seconds
        if due and self._kill_hard(run_id):
            self._step("sigkill")
            self.state.clear_guard()

    def _announce(
        self, g: dict[str, Any], action: str, available: int, current: int
    ) -> None:
        run_id = g["run_id"]
        self.state.pause()
        self._step("paused")
        self._write_report(run_id, action, available, current)
        self._step("reported")
        self._record_once(run_id, action, current)
        self._step("recorded")
        g["recorded"] = True
        self._save(g, "announced")

    def _kill_hard(self, run_id: str) -> bool:
        if self._signal(run_id, sig.SIGKILL):
            return True
        try:
            self.cg.kill(run_id)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return True

    def _in_scope(self, run_id: str, pid: int) -> bool:
        try:
            return pid in self.cg.procs(run_id)
        except OSError:
            return False

    def _signal(self, run_id: str, signum: int) -> bool:
        try:
            pids = self.cg.procs(run_id)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        results = [
            self.send(pid, signum, lambda p=pid: self._in_scope(run_id, p)) is not False
            for pid in pids
        ]
        return all(results)

    def _record_once(self, run_id: str, action: str, current: int) -> None:
        killed = action == "killed"
        for row in self.state.records():
            if (
                row["status"] == "guard"
                and row["run_id"] == run_id
                and row["killed"] == killed
            ):
                return
        meta = self.state.active().get(run_id, {})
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
        meta = self.state.active().get(run_id, {})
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
