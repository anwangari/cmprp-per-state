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
from .state import State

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


Sender = Callable[[int, int, Callable[[], bool]], None]


class Guard:
    """One per memrun process; acts only while it holds guard.lock.

    The target, phase and deadlines live in `.memrun/guard.json`, so a new
    holder resumes where the last one stopped.
    """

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
        self.history: dict[str, deque[int]] = {}
        self.peaks: dict[str, int] = {}

    def poll(self, available: int, scopes: dict[str, int]) -> None:
        self._observe(scopes)
        low = available < self.cfg.kill_floor_gb * GIB
        if self.lock_fd is None:
            if not (low or self.state.load_guard()):
                return
            self.lock_fd = try_lock(self.state.guard_lock)
            if self.lock_fd is None:
                return
        try:
            pending = self.state.load_guard()
            if pending:
                self._tend(pending, available, scopes)
            elif low:
                self._freeze(available, scopes)
        except OSError as err:
            print(f"memrun guard: {err}", file=sys.stderr)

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
        self.cg.freeze(culprit)
        pending = {"run_id": culprit, "phase": "freezing", "since": self.clock.time()}
        self.state.save_guard(pending)
        self._tend(pending, available, scopes)

    def _tend(self, g: dict[str, Any], available: int, scopes: dict[str, int]) -> None:
        run_id, now = g["run_id"], self.clock.time()
        if run_id not in scopes:
            self.state.clear_guard()
        elif g["phase"] == "freezing":
            self._confirm_freeze(g, available, scopes[run_id], now)
        elif g["phase"] == "terminating":
            if now - g["termed_at"] >= self.cfg.grace_seconds:
                self._signal(run_id, sig.SIGKILL)
                self.state.clear_guard()
        else:
            self._tend_frozen(g, available, scopes, now)

    def _confirm_freeze(
        self, g: dict[str, Any], available: int, current: int, now: float
    ) -> None:
        run_id = g["run_id"]
        if self.cg.is_frozen(run_id):
            g.update(phase="frozen", below_since=now)
            self.state.save_guard(g)
            self._record(run_id, "frozen", available, current)
        elif now - g["since"] >= self.cfg.grace_seconds:
            self.cg.thaw(run_id)
            self.state.clear_guard()

    def _tend_frozen(
        self, g: dict[str, Any], available: int, scopes: dict[str, int], now: float
    ) -> None:
        run_id = g["run_id"]
        if available >= self.cfg.kill_floor_gb * GIB:
            if g["below_since"] is not None:
                g["below_since"] = None
                self.state.save_guard(g)
            if set(scopes) == {run_id}:
                self.cg.thaw(run_id)
                self.state.clear_guard()
        elif g["below_since"] is None:
            g["below_since"] = now
            self.state.save_guard(g)
        elif now - g["below_since"] >= self.cfg.grace_seconds:
            self._kill(g, available, scopes[run_id], now)

    def _kill(
        self, g: dict[str, Any], available: int, current: int, now: float
    ) -> None:
        run_id = g["run_id"]
        self.state.mark_killed(run_id)
        self.cg.thaw(run_id)
        self._signal(run_id, sig.SIGTERM)
        g.update(phase="terminating", termed_at=now)
        self.state.save_guard(g)
        self._record(run_id, "killed", available, current)

    def _in_scope(self, run_id: str, pid: int) -> bool:
        try:
            return pid in self.cg.procs(run_id)
        except OSError:
            return False

    def _signal(self, run_id: str, signum: int) -> None:
        try:
            pids = self.cg.procs(run_id)
        except OSError:
            return
        for pid in pids:
            self.send(pid, signum, lambda p=pid: self._in_scope(run_id, p))

    def _record(self, run_id: str, action: str, available: int, current: int) -> None:
        meta = self.state.active().get(run_id, {})
        hist = self.history.get(run_id) or deque([current])
        peak = max(self.peaks.get(run_id, 0), current)
        key = meta.get("key", "")
        self.state.append(
            tracker.make_record(
                run_id=run_id, key=key, issue=meta.get("issue"), role=meta.get("role"),
                provider=meta.get("provider"), cmd=meta.get("cmd", ""),
                started=iso(meta.get("started", 0)), ended=iso(self.clock.time()),
                peak_mb=peak // MIB, exit_code=None, cls="high", status="guard",
                killed=action == "killed",
            )
        )  # fmt: skip
        self.state.pause()
        lines = [
            f"run_id: {run_id}",
            f"key: {key}",
            f"issue: {meta.get('issue')}",
            f"action: {action}",
            f"MemAvailable_mb: {available // MIB}",
            f"memory.current_mb: {current // MIB}",
            f"growth_mb: {(current - hist[0]) // MIB}",
        ]
        self.state.write_report(run_id, "\n".join(lines) + "\n")
