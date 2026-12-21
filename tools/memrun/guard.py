"""Guard: freeze the culprit below the floor, kill it if memory stays low."""

from __future__ import annotations

import os
import signal as sig
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from cmprp.locks import try_lock

from . import tracker
from .cgroups import Cgroups
from .clock import iso
from .config import GIB, MIB, Config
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


@dataclass
class Frozen:
    run_id: str
    below_since: float | None = None
    termed_at: float | None = None


class Guard:
    def __init__(
        self,
        state: State,
        cfg: Config,
        cgroups: Cgroups,
        clock: Any,
        send_signal: Callable[[int, int], None] = os.kill,
    ) -> None:
        self.state, self.cfg, self.cg = state, cfg, cgroups
        self.clock, self.send = clock, send_signal
        self.lock_fd: int | None = None
        self.frozen: Frozen | None = None
        self.history: dict[str, deque[int]] = {}

    def poll(self, available: int, scopes: dict[str, int]) -> None:
        self._observe(scopes)
        floor = self.cfg.kill_floor_gb * GIB
        if self.lock_fd is None and (available >= floor or not self._take_lock(scopes)):
            return
        if self.frozen:
            self._tend(available, scopes)
        elif available < floor:
            self._freeze(available, scopes)

    def _observe(self, scopes: dict[str, int]) -> None:
        for run_id, cur in scopes.items():
            self.history.setdefault(run_id, deque(maxlen=POLLS)).append(cur)
        for run_id in set(self.history) - set(scopes):
            del self.history[run_id]

    def _take_lock(self, scopes: dict[str, int]) -> bool:
        self.lock_fd = try_lock(self.state.guard_lock)
        if self.lock_fd is None:
            return False
        for run_id in scopes:
            if self.cg.is_frozen(run_id):
                self.frozen = Frozen(run_id)
        return True

    def _freeze(self, available: int, scopes: dict[str, int]) -> None:
        active = self.state.active()
        records = self.state.records()
        expected = {}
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
        if not self.cg.is_frozen(culprit):
            return
        self.frozen = Frozen(culprit)
        self._record(culprit, "frozen", available, scopes[culprit])

    def _tend(self, available: int, scopes: dict[str, int]) -> None:
        f = self.frozen
        assert f is not None
        now = self.clock.time()
        if f.run_id not in scopes:
            self.frozen = None
        elif f.termed_at is not None:
            if now - f.termed_at >= self.cfg.grace_seconds:
                self._signal(f.run_id, sig.SIGKILL)
                self.frozen = None
        elif available >= self.cfg.kill_floor_gb * GIB:
            f.below_since = None
            if set(scopes) == {f.run_id}:
                self.cg.thaw(f.run_id)
                self.frozen = None
        else:
            f.below_since = f.below_since if f.below_since is not None else now
            if now - f.below_since >= self.cfg.grace_seconds:
                self._kill(f, available, scopes[f.run_id])

    def _kill(self, f: Frozen, available: int, current: int) -> None:
        self.state.mark_killed(f.run_id)
        self._signal(f.run_id, sig.SIGTERM)
        self.cg.thaw(f.run_id)
        f.termed_at = self.clock.time()
        self._record(f.run_id, "killed", available, current)

    def _signal(self, run_id: str, signum: int) -> None:
        for pid in self.cg.procs(run_id):
            self.send(pid, signum)

    def _record(self, run_id: str, action: str, available: int, current: int) -> None:
        meta = self.state.active().get(run_id, {})
        hist = self.history.get(run_id) or deque([current])
        now = iso(self.clock.time())
        key = meta.get("key", "")
        self.state.append(
            tracker.make_record(
                run_id=run_id, key=key, issue=meta.get("issue"), role=meta.get("role"),
                provider=meta.get("provider"), cmd=meta.get("cmd", ""),
                started=iso(meta.get("started", 0)), ended=now, peak_mb=current // MIB,
                exit_code=None, cls="high", status="guard", killed=action == "killed",
            )
        )  # fmt: skip
        self.state.pause()
        self.state.write_report(
            run_id,
            "\n".join(
                [
                    f"run_id: {run_id}",
                    f"key: {key}",
                    f"issue: {meta.get('issue')}",
                    f"action: {action}",
                    f"MemAvailable_mb: {available // MIB}",
                    f"memory.current_mb: {current // MIB}",
                    f"growth_mb: {(current - hist[0]) // MIB}",
                ]
            )
            + "\n",
        )
