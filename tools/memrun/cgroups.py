"""memrun.slice cgroup access. Only `memrun-<id>.scope` dirs under the root."""

from __future__ import annotations

import os
import re
from pathlib import Path

RUN_ID = re.compile(r"^[A-Za-z0-9]+$")
SCOPE = re.compile(r"^memrun-([A-Za-z0-9]+)\.scope$")


def default_root(uid: int | None = None) -> Path:
    """The user manager's memrun.slice, where `systemd-run --user` puts scopes."""
    uid = os.getuid() if uid is None else uid
    user = Path(f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service")
    return user / "memrun.slice"


class Cgroups:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _scope(self, run_id: str) -> Path:
        if not RUN_ID.match(run_id):
            raise ValueError(f"bad run id: {run_id!r}")
        return self.root / f"memrun-{run_id}.scope"

    def scopes(self) -> dict[str, int]:
        """run_id -> memory.current bytes for every scope in the slice."""
        found: dict[str, int] = {}
        if not self.root.is_dir():
            return found
        for entry in self.root.iterdir():
            m = SCOPE.match(entry.name)
            if m:
                try:
                    found[m.group(1)] = int((entry / "memory.current").read_text())
                except (OSError, ValueError):
                    continue
        return found

    def procs(self, run_id: str) -> list[int]:
        text = (self._scope(run_id) / "cgroup.procs").read_text()
        return [int(p) for p in text.split()]

    def freeze(self, run_id: str) -> None:
        (self._scope(run_id) / "cgroup.freeze").write_text("1")

    def thaw(self, run_id: str) -> None:
        (self._scope(run_id) / "cgroup.freeze").write_text("0")

    def is_frozen(self, run_id: str) -> bool:
        events = (self._scope(run_id) / "cgroup.events").read_text()
        return "frozen 1" in events.splitlines()

    def kill(self, run_id: str) -> None:
        """SIGKILL every process in the scope via cgroup.kill."""
        (self._scope(run_id) / "cgroup.kill").write_text("1")

    def gone(self, run_id: str) -> bool:
        """True only when the scope dir is confirmed absent."""
        try:
            os.stat(self._scope(run_id))
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return False
