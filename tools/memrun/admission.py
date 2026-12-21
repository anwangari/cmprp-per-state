"""Admission: class lookup, memory check, high lock (ADR-012 step 1-2)."""

from __future__ import annotations

from dataclasses import dataclass

from cmprp.locks import try_lock

from . import tracker
from .config import GIB, MIB, Config
from .state import State


@dataclass
class Decision:
    admitted: bool
    cls: str
    lock_fd: int | None = None
    reason: str = ""


def admit(state: State, cfg: Config, available: int, key: str) -> Decision:
    if state.paused.exists():
        return Decision(False, "normal", reason="paused")
    records = state.records()
    cls = tracker.classify(records, key, cfg.high_peak_gb * 1024)
    if cls == "normal":
        ok = available >= cfg.admit_min_gb * GIB
        return Decision(ok, cls, reason="" if ok else "low memory")
    peak = tracker.last_done_peak(records, key)
    expected = peak * MIB if peak is not None else cfg.high_peak_gb * GIB
    if available < expected + cfg.admit_min_gb * GIB:
        return Decision(False, cls, reason="low memory")
    fd = try_lock(state.high_lock)
    if fd is None:
        return Decision(False, cls, reason="high lock busy")
    return Decision(True, cls, lock_fd=fd)
