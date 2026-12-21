"""`.memrun/runs.jsonl`: one JSON line per run, appended under flock."""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
from typing import Any

FIELDS = (
    "run_id", "key", "issue", "role", "provider", "cmd", "started", "ended",
    "peak_mb", "exit", "class", "status", "killed",
)  # fmt: skip
HISTORY = ("done", "killed", "guard")


def make_record(
    *, run_id: str, key: str, issue: int | None, role: str | None,
    provider: str | None, cmd: str, started: str, ended: str, peak_mb: int,
    exit_code: int | None, cls: str, status: str, killed: bool,
) -> dict[str, Any]:  # fmt: skip
    return {
        "run_id": run_id, "key": key, "issue": issue, "role": role,
        "provider": provider, "cmd": cmd, "started": started, "ended": ended,
        "peak_mb": peak_mb, "exit": exit_code, "class": cls, "status": status,
        "killed": killed,
    }  # fmt: skip


def append(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({k: record[k] for k in FIELDS}, separators=(",", ":")) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, line.encode())
    finally:
        os.close(fd)


def read(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def classify(records: list[dict[str, Any]], key: str, high_peak_mb: float) -> str:
    for rec in reversed(records):
        if rec["key"] == key and rec["status"] in HISTORY:
            if rec["status"] != "done":
                return "high"
            return "high" if rec["peak_mb"] > high_peak_mb else "normal"
    return "normal"


def last_done_peak(records: list[dict[str, Any]], key: str) -> int | None:
    for rec in reversed(records):
        if rec["key"] == key and rec["status"] == "done":
            return rec["peak_mb"]
    return None
