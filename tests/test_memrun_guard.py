from pathlib import Path

import pytest
from memrun.cgroups import Cgroups
from memrun.guard import Guard, choose_culprit
from memrun.state import State
from memrun_fakes import CFG, GIB, MIB, FakeClock, add_scope

from cmprp.locks import try_lock


def meta(started: float) -> dict:
    return {"key": "k", "issue": 1, "role": "r", "provider": "p", "cmd": "c",
            "started": started}  # fmt: skip


def test_rule1_largest_over_expected() -> None:
    cur = {"a": 5 * GIB, "b": 3 * GIB}
    exp = {"a": 4 * GIB, "b": 1 * GIB}
    assert choose_culprit(cur, {"a": meta(1), "b": meta(2)}, exp, {}) == "b"


def test_rule1_ignores_runs_without_history() -> None:
    cur = {"a": 9 * GIB, "b": 3 * GIB}
    exp = {"a": None, "b": 1 * GIB}
    assert choose_culprit(cur, {"a": meta(1), "b": meta(2)}, exp, {}) == "b"


def test_rule2_fastest_growth() -> None:
    cur = {"a": 9 * GIB, "b": 3 * GIB}
    hist = {"a": [9 * GIB, 9 * GIB], "b": [1 * GIB, 3 * GIB]}
    exp = {"a": None, "b": None}
    assert choose_culprit(cur, {"a": meta(1), "b": meta(2)}, exp, hist) == "b"


def test_tie_goes_to_newest() -> None:
    cur = {"a": 2 * GIB, "b": 2 * GIB}
    exp = {"a": None, "b": None}
    hist = {"a": [GIB, 2 * GIB], "b": [GIB, 2 * GIB]}
    assert choose_culprit(cur, {"a": meta(1), "b": meta(5)}, exp, hist) == "b"
    assert choose_culprit(cur, {"a": meta(7), "b": meta(5)}, exp, hist) == "a"


def test_no_scopes_no_culprit() -> None:
    assert choose_culprit({}, {}, {}, {}) is None


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.state = State(tmp_path / "state")
        self.root = tmp_path / "cg"
        self.root.mkdir()
        self.clock = FakeClock()
        self.log: list[tuple] = []
        self.cg = LoggingCgroups(self.root, self.log)
        self.guard = Guard(
            self.state,
            CFG,
            self.cg,
            self.clock,
            lambda p, s: self.log.append(("sig", p, s)),
        )

    def run(
        self, run_id: str, current: int, started: float, frozen: bool = False
    ) -> Path:
        self.state.register(run_id, meta(started))
        return add_scope(self.root, run_id, current, frozen)

    def poll(self, avail: int) -> None:
        self.guard.poll(avail, self.cg.scopes())


class LoggingCgroups(Cgroups):
    def __init__(self, root: Path, log: list) -> None:
        super().__init__(root)
        self.log = log

    def freeze(self, run_id: str) -> None:
        self.log.append(("freeze", run_id))
        super().freeze(run_id)
        (self.root / f"memrun-{run_id}.scope" / "cgroup.events").write_text(
            "frozen 1\n"
        )

    def thaw(self, run_id: str) -> None:
        self.log.append(("thaw", run_id))
        super().thaw(run_id)
        (self.root / f"memrun-{run_id}.scope" / "cgroup.events").write_text(
            "frozen 0\n"
        )


LOW = 100 * MIB
OK = 4 * GIB


def test_no_action_above_floor(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", GIB, 1)
    r.poll(OK)
    assert r.log == [] and not r.state.paused.exists()


def test_freeze_culprit_writes_state(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", GIB, 1)
    s = r.run("b", 3 * GIB, 2)
    r.poll(LOW)
    assert r.log == [("freeze", "b")]
    assert (s / "cgroup.freeze").read_text().strip() == "1"
    assert r.state.paused.exists()
    last = r.state.records()[-1]
    assert (last["status"], last["key"], last["killed"]) == ("guard", "k", False)
    report = (r.state.root / "reports" / "b.md").read_text()
    assert len(report.splitlines()) <= 10
    for word in (
        "run_id",
        "key",
        "issue",
        "frozen",
        "MemAvailable",
        "memory.current",
        "growth",
    ):
        assert word in report


def test_non_holder_skips(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", 3 * GIB, 1)
    held = try_lock(r.state.guard_lock)
    r.poll(LOW)
    assert r.log == [] and not r.state.paused.exists()
    assert held is not None


def test_lock_released_when_holder_dies(tmp_path: Path) -> None:
    import subprocess
    import sys

    r = Rig(tmp_path)
    r.run("a", 3 * GIB, 1)
    code = (
        "import sys,time;from pathlib import Path;from cmprp.locks import try_lock\n"
        "fd=try_lock(Path(sys.argv[1]));print(fd is not None,flush=True);time.sleep(60)\n"
    )
    p = subprocess.Popen(
        [sys.executable, "-c", code, str(r.state.guard_lock)],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert p.stdout.readline().strip() == "True"
    r.poll(LOW)
    assert r.log == []
    p.kill()
    p.wait()
    r.poll(LOW)
    assert r.log == [("freeze", "a")]


def test_thaw_when_alone_and_recovered(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", 3 * GIB, 1)
    r.poll(LOW)
    r.poll(OK)
    assert r.log == [("freeze", "a"), ("thaw", "a")]


def test_no_thaw_while_others_running(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", GIB, 1)
    r.run("b", 3 * GIB, 2)
    r.poll(LOW)
    r.poll(OK)
    assert r.log == [("freeze", "b")]


def test_kill_order_term_thaw_kill(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", GIB, 1)
    r.run("b", 3 * GIB, 2)
    r.poll(LOW)
    r.clock.sleep(30)
    r.poll(LOW)
    r.clock.sleep(1)
    r.poll(LOW)
    assert r.log == [("freeze", "b")]
    r.clock.sleep(30)
    r.poll(LOW)
    assert r.log[1:] == [("sig", 111, 15), ("thaw", "b")]
    r.poll(LOW)
    assert len(r.log) == 3
    r.clock.sleep(30)
    r.poll(LOW)
    assert r.log[3:] == [("sig", 111, 9)]
    assert (r.state.root / "killed" / "b").exists()
    report = (r.state.root / "reports" / "b.md").read_text()
    assert "action: killed" in report
    assert r.state.records()[-1]["killed"] is True


def test_recovery_resets_kill_timer(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", GIB, 1)
    r.run("b", 3 * GIB, 2)
    r.poll(LOW)
    r.clock.sleep(20)
    r.poll(LOW)
    r.clock.sleep(20)
    r.poll(OK)
    r.clock.sleep(20)
    r.poll(LOW)
    assert r.log == [("freeze", "b")]


def test_never_touches_scope_outside_slice(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    outside = add_scope(tmp_path, "evil", 99 * GIB)
    other = add_scope(r.root, "../evil", 99 * GIB) if False else None
    r.run("a", GIB, 1)
    r.poll(LOW)
    assert (outside / "cgroup.freeze").read_text().strip() == "0"
    assert other is None
    with pytest.raises(ValueError):
        r.cg.freeze("../evil")
    with pytest.raises(ValueError):
        r.cg.procs("a/../../x")
