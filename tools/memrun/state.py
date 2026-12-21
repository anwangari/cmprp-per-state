"""The `.memrun/` directory: tracker, locks, pause flag, active runs, reports."""

from __future__ import annotations

import json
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

    def load_guard(self) -> dict[str, Any] | None:
        try:
            return json.loads(self.guard_file.read_text())
        except (OSError, ValueError):
            return None

    def save_guard(self, data: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.guard_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(self.guard_file)

    def clear_guard(self) -> None:
        self.guard_file.unlink(missing_ok=True)
