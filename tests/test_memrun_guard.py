import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from memrun.cgroups import Cgroups, default_root
from memrun.guard import Guard, choose_culprit
from memrun.procs import pidfd_signal
from memrun.state import State
from memrun_fakes import CFG, GIB, MIB, FakeClock, add_scope

from cmprp.locks import try_lock


def meta(started: float) -> dict:
    return {"key": "k", "issue": 1, "role": "r", "provider": "p", "cmd": "c",
            "started": started}  # fmt: skip


def test_rule1_older_run_wins_on_score() -> None:
    cur = {"old": 5 * GIB, "new": 3 * GIB}
    exp = {"old": 1 * GIB, "new": 2 * GIB}
    assert choose_culprit(cur, {"old": meta(1), "new": meta(9)}, exp, {}) == "old"


def test_rule1_ignores_runs_without_history() -> None:
    cur = {"a": 9 * GIB, "b": 3 * GIB}
    exp = {"a": None, "b": 1 * GIB}
    assert choose_culprit(cur, {"a": meta(9), "b": meta(2)}, exp, {}) == "b"


def test_rule2_older_run_wins_on_growth() -> None:
    cur = {"old": 5 * GIB, "new": 5 * GIB}
    hist = {"old": [1 * GIB, 5 * GIB], "new": [4 * GIB, 5 * GIB]}
    exp = {"old": None, "new": None}
    assert choose_culprit(cur, {"old": meta(1), "new": meta(9)}, exp, hist) == "old"


def test_tie_goes_to_newest() -> None:
    cur = {"a": 2 * GIB, "b": 2 * GIB}
    exp = {"a": None, "b": None}
    hist = {"a": [GIB, 2 * GIB], "b": [GIB, 2 * GIB]}
    assert choose_culprit(cur, {"a": meta(1), "b": meta(5)}, exp, hist) == "b"
    assert choose_culprit(cur, {"a": meta(7), "b": meta(5)}, exp, hist) == "a"


def test_no_scopes_no_culprit() -> None:
    assert choose_culprit({}, {}, {}, {}) is None


class LoggingCgroups(Cgroups):
    def __init__(self, root: Path, log: list) -> None:
        super().__init__(root)
        self.log = log
        self.auto_ack = True

    def _events(self, run_id: str) -> Path:
        return self.root / f"memrun-{run_id}.scope" / "cgroup.events"

    def freeze(self, run_id: str) -> None:
        self.log.append(("freeze", run_id))
        super().freeze(run_id)
        if self.auto_ack:
            self.ack(run_id)

    def ack(self, run_id: str) -> None:
        self._events(run_id).write_text("frozen 1\n")

    def thaw(self, run_id: str) -> None:
        self.log.append(("thaw", run_id))
        super().thaw(run_id)
        self._events(run_id).write_text("frozen 0\n")


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.state = State(tmp_path / "state")
        self.root = tmp_path / "cg"
        self.root.mkdir()
        self.clock = FakeClock()
        self.log: list[tuple] = []
        self.cg = LoggingCgroups(self.root, self.log)
        self.guard = self.new_guard()

    def new_guard(self) -> Guard:
        def send(pid: int, sig: int, verify) -> None:
            self.log.append(("sig", pid, sig))

        return Guard(self.state, CFG, self.cg, self.clock, send)

    def new_holder(self) -> None:
        if self.guard.lock_fd is not None:
            os.close(self.guard.lock_fd)
        self.guard = self.new_guard()

    def run(self, run_id: str, current: int, started: float) -> Path:
        self.state.register(run_id, meta(started))
        return add_scope(self.root, run_id, current)

    def set_current(self, run_id: str, current: int) -> None:
        (self.root / f"memrun-{run_id}.scope" / "memory.current").write_text(
            f"{current}\n"
        )

    def end(self, run_id: str) -> None:
        for f in (self.root / f"memrun-{run_id}.scope").iterdir():
            f.unlink()
        (self.root / f"memrun-{run_id}.scope").rmdir()

    def poll(self, avail: int) -> None:
        self.guard.poll(avail, self.cg.scopes())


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


def test_delayed_freeze_ack_is_tracked(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.cg.auto_ack = False
    r.run("a", 3 * GIB, 1)
    r.poll(LOW)
    assert not r.state.paused.exists() and r.state.records() == []
    r.poll(LOW)
    assert not r.state.paused.exists()
    r.cg.ack("a")
    r.poll(LOW)
    assert r.state.paused.exists()
    assert r.state.records()[-1]["status"] == "guard"
    assert r.log == [("freeze", "a")]


def test_unacked_freeze_is_abandoned_after_grace(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.cg.auto_ack = False
    r.run("a", 3 * GIB, 1)
    r.poll(LOW)
    r.clock.sleep(30)
    r.poll(LOW)
    assert r.log == [("freeze", "a"), ("thaw", "a")]
    assert r.state.load_guard() is None


def test_non_holder_skips(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", 3 * GIB, 1)
    held = try_lock(r.state.guard_lock)
    r.poll(LOW)
    assert r.log == [] and not r.state.paused.exists()
    assert held is not None


def test_lock_released_when_holder_dies(tmp_path: Path) -> None:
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
    assert p.stdout is not None and p.stdout.readline().strip() == "True"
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
    assert r.state.load_guard() is None


def test_no_thaw_while_others_running(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", GIB, 1)
    r.run("b", 3 * GIB, 2)
    r.poll(LOW)
    r.poll(OK)
    assert r.log == [("freeze", "b")]


def kill_rig(tmp_path: Path) -> Rig:
    r = Rig(tmp_path)
    r.run("a", GIB, 1)
    r.run("b", 3 * GIB, 2)
    r.poll(LOW)
    return r


def test_kill_order_thaw_term_then_kill(tmp_path: Path) -> None:
    r = kill_rig(tmp_path)
    r.clock.sleep(29)
    r.poll(LOW)
    assert r.log == [("freeze", "b")]
    r.clock.sleep(1)
    r.poll(LOW)
    assert r.log[1:] == [("thaw", "b"), ("sig", 111, signal.SIGTERM)]
    r.clock.sleep(29)
    r.poll(LOW)
    assert len(r.log) == 3
    r.clock.sleep(1)
    r.poll(LOW)
    assert r.log[3:] == [("sig", 111, signal.SIGKILL)]
    assert (r.state.root / "killed" / "b").exists()
    assert "action: killed" in (r.state.root / "reports" / "b.md").read_text()
    assert r.state.records()[-1]["killed"] is True


def test_recovery_resets_kill_timer(tmp_path: Path) -> None:
    r = kill_rig(tmp_path)
    r.clock.sleep(20)
    r.poll(LOW)
    r.clock.sleep(5)
    r.poll(OK)
    r.clock.sleep(20)
    r.poll(LOW)
    r.clock.sleep(20)
    r.poll(LOW)
    assert r.log == [("freeze", "b")]


def test_successor_sends_sigkill_after_holder_exit(tmp_path: Path) -> None:
    r = kill_rig(tmp_path)
    r.clock.sleep(30)
    r.poll(LOW)
    r.new_holder()
    r.clock.sleep(29)
    r.poll(OK)
    assert r.log[-1] == ("sig", 111, signal.SIGTERM)
    r.clock.sleep(1)
    r.poll(OK)
    assert r.log[-1] == ("sig", 111, signal.SIGKILL)


def test_successor_thaws_after_holder_exit_while_frozen(tmp_path: Path) -> None:
    r = kill_rig(tmp_path)
    r.new_holder()
    r.poll(OK)
    assert r.log == [("freeze", "b")]
    r.end("a")
    r.new_holder()
    r.poll(OK)
    assert r.log == [("freeze", "b"), ("thaw", "b")]
    assert r.state.load_guard() is None


def test_guard_row_keeps_max_peak(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", 5 * GIB, 1)
    r.poll(OK)
    r.set_current("a", 3 * GIB)
    r.poll(LOW)
    assert r.state.records()[-1]["peak_mb"] == 5120
    report = (r.state.root / "reports" / "a.md").read_text()
    assert "memory.current_mb: 3072" in report


def test_growth_sample_ages_out_of_window(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("old", GIB, 1)
    r.run("new", GIB, 9)
    steps = [(1, 1), (6, 2), (6, 3), (6, 4), (6, 5), (6, 5.5), (6, 6)]
    for old, new in steps:
        r.set_current("old", int(old * GIB))
        r.set_current("new", int(new * GIB))
        r.poll(OK)
    r.set_current("old", 6 * GIB)
    r.set_current("new", 6 * GIB)
    r.poll(LOW)
    assert r.log == [("freeze", "new")]


def test_vanished_scope_does_not_abort(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.state.register("ghost", meta(1))
    r.guard.poll(LOW, {"ghost": 3 * GIB})
    assert r.state.paused.exists() is False


def test_never_touches_scope_outside_slice(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    outside = add_scope(tmp_path, "evil", 99 * GIB)
    r.run("a", GIB, 1)
    r.poll(LOW)
    assert (outside / "cgroup.freeze").read_text().strip() == "0"
    with pytest.raises(ValueError):
        r.cg.freeze("../evil")
    with pytest.raises(ValueError):
        r.cg.procs("a/../../x")


def test_default_root_is_user_manager_slice() -> None:
    assert default_root(1234) == Path(
        "/sys/fs/cgroup/user.slice/user-1234.slice/user@1234.service/memrun.slice"
    )


@pytest.fixture
def sleeper():
    proc = subprocess.Popen(["sleep", "30"])
    yield proc
    proc.kill()
    proc.wait()


def test_pidfd_signal_skips_unverified_pid(sleeper: subprocess.Popen) -> None:
    pidfd_signal(sleeper.pid, signal.SIGTERM, lambda: False)
    assert sleeper.poll() is None


def test_pidfd_signal_kills_verified_pid(sleeper: subprocess.Popen) -> None:
    pidfd_signal(sleeper.pid, signal.SIGTERM, lambda: True)
    assert sleeper.wait(timeout=5) == -signal.SIGTERM


def test_pidfd_signal_tolerates_vanished_pid() -> None:
    p = subprocess.Popen(["true"])
    p.wait()
    pidfd_signal(p.pid, signal.SIGTERM, lambda: True)


def test_pidfd_verify_runs_after_pidfd_open(sleeper: subprocess.Popen) -> None:
    order: list[str] = []
    real = os.pidfd_open

    def spy(pid: int) -> int:
        order.append("open")
        return real(pid)

    os.pidfd_open = spy  # type: ignore[assignment]
    try:
        pidfd_signal(
            sleeper.pid, signal.SIGTERM, lambda: order.append("verify") is None
        )
    finally:
        os.pidfd_open = real
    assert order == ["open", "verify"]
