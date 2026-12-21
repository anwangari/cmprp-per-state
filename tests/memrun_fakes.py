"""Fakes for memrun tests: meminfo, cgroup tree, clock, launcher, signals."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from memrun.config import Config
from memrun.runner import Deps
from memrun.state import State

MIB = 1024**2
GIB = 1024**3
T0 = 1_700_000_000.0
CFG = Config(
    total_gb=16,
    admit_min_gb=2,
    high_peak_gb=6,
    kill_floor_gb=0.5,
    poll_seconds=2,
    grace_seconds=30,
)


class FakeClock:
    def __init__(self) -> None:
        self.t = T0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


def write_meminfo(path: Path, available_bytes: int) -> None:
    kb = available_bytes // 1024
    path.write_text(f"MemTotal:       16777216 kB\nMemAvailable:   {kb} kB\n")


def add_scope(
    root: Path, run_id: str, current: int, frozen: bool = False, pids: str = "111\n"
) -> Path:
    scope = root / f"memrun-{run_id}.scope"
    scope.mkdir(parents=True, exist_ok=True)
    (scope / "memory.current").write_text(f"{current}\n")
    (scope / "cgroup.freeze").write_text("0\n")
    (scope / "cgroup.procs").write_text(pids)
    set_frozen(scope, frozen)
    return scope


def set_frozen(scope: Path, frozen: bool) -> None:
    (scope / "cgroup.events").write_text(f"populated 1\nfrozen {int(frozen)}\n")


class FakeProc:
    def __init__(
        self, returncode: int, polls: int, on_poll: Callable[[int], None] | None
    ) -> None:
        self.returncode = returncode
        self.polls = polls
        self.on_poll = on_poll
        self.n = 0

    def poll(self) -> int | None:
        self.n += 1
        if self.on_poll:
            self.on_poll(self.n)
        return self.returncode if self.n > self.polls else None


class FakeLauncher:
    def __init__(
        self,
        cgroup_root: Path,
        returncode: int = 0,
        polls: int = 0,
        currents: list[int] | None = None,
    ) -> None:
        self.cgroup_root = cgroup_root
        self.returncode = returncode
        self.polls = polls
        self.currents = currents or []
        self.calls: list[tuple[list[str], dict[str, str]]] = []

    def __call__(self, argv: list[str], env: dict[str, str]) -> FakeProc:
        self.calls.append((argv, env))
        unit = next(a for a in argv if a.startswith("--unit="))[len("--unit=memrun-") :]
        scope = add_scope(self.cgroup_root, unit, 0)

        def on_poll(n: int) -> None:
            if n <= len(self.currents):
                (scope / "memory.current").write_text(f"{self.currents[n - 1]}\n")

        return FakeProc(self.returncode, self.polls, on_poll)


def make_deps(
    tmp_path: Path,
    available: int = 8 * GIB,
    launcher: FakeLauncher | None = None,
    cfg: Config = CFG,
    ids: list[str] | None = None,
) -> Deps:
    meminfo = tmp_path / "meminfo"
    write_meminfo(meminfo, available)
    root = tmp_path / "cg"
    root.mkdir(exist_ok=True)
    id_iter = iter(ids or [f"r{i}" for i in range(50)])
    return Deps(
        state=State(tmp_path / "state"),
        config=cfg,
        meminfo=meminfo,
        cgroup_root=root,
        clock=FakeClock(),
        launch=launcher or FakeLauncher(root),
        signal=lambda pid, sig, ok: None,
        env={},
        new_id=lambda: next(id_iter),
    )
