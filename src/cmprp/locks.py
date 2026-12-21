"""Advisory locks shared by memrun and heavy pipeline steps (ADR-012)."""

from __future__ import annotations

import fcntl
import os
import subprocess
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

RUN_ID_ENV = "MEMRUN_RUN_ID"
STATE_DIR_ENV = "MEMRUN_STATE_DIR"


class HighLockBusy(RuntimeError):
    """Another high-memory run holds the lock."""


def state_dir(
    cwd: Path | None = None,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    env: Mapping[str, str] | None = None,
) -> Path:
    """`.memrun/` in the main checkout, shared by all worktrees."""
    override = (os.environ if env is None else env).get(STATE_DIR_ENV)
    if override:
        return Path(override)
    cwd = cwd or Path.cwd()
    try:
        out = run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return cwd / ".memrun"
    return Path(out).parent / ".memrun"


def try_lock(path: Path) -> int | None:
    """Take an exclusive non-blocking flock; return the fd, or None if busy."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


@contextmanager
def high_lock(
    directory: Path | None = None, env: Mapping[str, str] | None = None
) -> Iterator[None]:
    """Hold `high.lock`; a no-op under memrun, which already holds it."""
    if RUN_ID_ENV in (os.environ if env is None else env):
        yield
        return
    fd = try_lock((directory or state_dir(env=env)) / "high.lock")
    if fd is None:
        raise HighLockBusy("another high-memory run holds .memrun/high.lock")
    try:
        yield
    finally:
        os.close(fd)
