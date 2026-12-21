"""The `.memrun/` directory: tracker, locks, pause flag, active runs, reports."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import tracker


class State:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.runs = root / "runs.jsonl"
        self.high_lock = root / "high.lock"
        self.guard_lock = root / "guard.lock"
        self.paused = root / "paused"
        self.guard_file = root / "guard.json"

    def records(self) -> list[dict[str, Any]]:
        return tracker.read(self.runs)

    def append(self, record: dict[str, Any]) -> None:
        tracker.append(self.runs, record)

    def pause(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.paused.touch()

    def register(self, run_id: str, meta: dict[str, Any]) -> None:
        path = self.root / "active" / f"{run_id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(meta))

    def unregister(self, run_id: str) -> None:
        (self.root / "active" / f"{run_id}.json").unlink(missing_ok=True)

    def prune_active(self, scope_gone: Callable[[str], bool]) -> None:
        """Drop active files whose memrun process and scope are both gone."""
        for run_id, meta in self.active().items():
            if scope_gone(run_id) and not _alive(meta.get("pid")):
                self.unregister(run_id)

    def active(self) -> dict[str, dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        for path in (self.root / "active").glob("*.json"):
            try:
                found[path.stem] = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
        return found

    def mark_killed(self, run_id: str) -> None:
        marker = self.root / "killed" / run_id
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()

    def pop_killed(self, run_id: str) -> bool:
        marker = self.root / "killed" / run_id
        existed = marker.exists()
        marker.unlink(missing_ok=True)
        return existed

    def write_report(self, run_id: str, text: str) -> None:
        path = self.root / "reports" / f"{run_id}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def guard_left(self) -> bool:
        return os.path.lexists(self.guard_file)

    def save_guard(self, data: dict[str, Any]) -> None:
        """Write temp, fsync, replace, fsync dir: the state is never half-written."""
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.guard_file.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        try:
            os.write(fd, json.dumps(data).encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, self.guard_file)
        dir_fd = os.open(self.root, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)

    def clear_guard(self) -> None:
        self.guard_file.unlink(missing_ok=True)


def _alive(pid: object) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True
