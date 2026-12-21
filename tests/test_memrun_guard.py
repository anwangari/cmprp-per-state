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


def test_rule1_winner_is_not_the_largest_run() -> None:
    cur = {"big": 9 * GIB, "small": 3 * GIB}
    exp = {"big": 8 * GIB, "small": 1 * GIB}
    assert choose_culprit(cur, {"big": meta(9), "small": meta(1)}, exp, {}) == "small"


def test_rule1_ignores_runs_without_history() -> None:
    cur = {"a": 9 * GIB, "b": 3 * GIB}
    exp = {"a": None, "b": 1 * GIB}
    assert choose_culprit(cur, {"a": meta(9), "b": meta(2)}, exp, {}) == "b"


def test_rule2_winner_is_not_the_largest_run() -> None:
    cur = {"big": 9 * GIB, "grow": 5 * GIB}
    hist = {"big": [9 * GIB, 9 * GIB], "grow": [1 * GIB, 5 * GIB]}
    exp = {"big": None, "grow": None}
    assert choose_culprit(cur, {"big": meta(9), "grow": meta(1)}, exp, hist) == "grow"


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
        self.root.mkdir(parents=True)
        self.clock = FakeClock()
        self.log: list[tuple] = []
        self.cg = LoggingCgroups(self.root, self.log)
        self.send_failures = 0
        self.guard = self.new_guard()

    def new_guard(self, step_hook=None) -> Guard:
        def send(pid: int, sig: int, verify) -> bool:
            if self.send_failures > 0:
                self.send_failures -= 1
                return False
            self.log.append(("sig", pid, sig))
            return True

        return Guard(self.state, CFG, self.cg, self.clock, send, step_hook)

    def new_holder(self, step_hook=None) -> None:
        if self.guard.lock_fd is not None:
            os.close(self.guard.lock_fd)
        self.guard = self.new_guard(step_hook)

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
    assert set(r.log) == {("freeze", "a")}


def test_unacked_freeze_is_abandoned_after_grace(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.cg.auto_ack = False
    r.run("a", 3 * GIB, 1)
    r.poll(LOW)
    r.clock.sleep(30)
    r.poll(LOW)
    assert set(r.log) == {("freeze", "a"), ("thaw", "a")}
    assert r.log[-1] == ("thaw", "a")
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
    assert ("sig", 111, signal.SIGKILL) not in r.log
    r.clock.sleep(1)
    r.poll(LOW)
    assert r.log[:3] == [("freeze", "b"), ("thaw", "b"), ("sig", 111, signal.SIGTERM)]
    assert r.log[-1] == ("sig", 111, signal.SIGKILL)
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
    assert ("sig", 111, signal.SIGTERM) in r.log
    assert ("sig", 111, signal.SIGKILL) not in r.log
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


def feed(r: Rig, old: list[float], new: list[float]) -> None:
    for o, n in zip(old, new, strict=True):
        r.set_current("old", int(o * GIB))
        r.set_current("new", int(n * GIB))
        r.poll(OK)
    r.poll(LOW)


def test_window_drops_early_jump_newer_wins(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("old", GIB, 1)
    r.run("new", GIB, 9)
    feed(r, [1, 8, 8, 8, 8, 8, 8], [1, 2, 3, 4, 5, 5.5, 6])
    assert r.log == [("freeze", "new")]


def test_window_drops_early_jump_older_wins(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("old", GIB, 1)
    r.run("new", GIB, 9)
    feed(r, [1, 2, 3, 4, 5, 6, 7], [1, 9, 9, 9, 9, 9, 9])
    assert r.log == [("freeze", "old")]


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


class Crash(Exception):
    pass


def crash_at(n: int):
    count = {"i": -1}

    def hook(name: str) -> None:
        count["i"] += 1
        if count["i"] == n:
            raise Crash(name)

    return hook


def freeze_scenario(r: Rig) -> None:
    r.run("a", GIB, 1)
    r.run("b", 3 * GIB, 2)
    r.poll(LOW)


def kill_scenario(r: Rig) -> None:
    freeze_scenario(r)
    r.clock.sleep(30)
    r.poll(LOW)
    r.clock.sleep(30)
    r.poll(LOW)


def step_names(tmp_path: Path, scenario) -> list[str]:
    r = Rig(tmp_path / "dry")
    seen: list[str] = []
    r.new_holder(seen.append)
    scenario(r)
    return seen


def test_freeze_survives_crash_at_every_step(tmp_path: Path) -> None:
    steps = step_names(tmp_path, freeze_scenario)
    assert len(steps) >= 4
    for n in range(len(steps)):
        r = Rig(tmp_path / f"f{n}")
        r.new_holder(crash_at(n))
        with pytest.raises(Crash):
            freeze_scenario(r)
        r.new_holder()
        r.poll(LOW)
        r.poll(LOW)
        rows = [x for x in r.state.records() if x["status"] == "guard"]
        assert [(x["run_id"], x["killed"]) for x in rows] == [("b", False)], steps[n]
        assert r.state.paused.exists(), steps[n]
        assert r.cg.is_frozen("b"), steps[n]
        assert (r.state.root / "reports" / "b.md").exists(), steps[n]
        assert (r.state.load_guard() or {}).get("recorded") is True, steps[n]


def test_kill_survives_crash_at_every_step(tmp_path: Path) -> None:
    steps = step_names(tmp_path, kill_scenario)
    assert {"sigterm", "sigkill"} <= set(steps)
    for n in range(len(steps)):
        r = Rig(tmp_path / f"k{n}")
        r.new_holder(crash_at(n))
        try:
            kill_scenario(r)
        except Crash:
            pass
        else:
            pytest.fail(f"no crash at step {n} {steps[n]}")
        r.new_holder()
        for _ in range(6):
            r.clock.sleep(31)
            r.poll(LOW)
            if ("sig", 111, signal.SIGKILL) in r.log and r.state.load_guard() is None:
                break
        sigs = [e[2] for e in r.log if e[0] == "sig"]
        assert signal.SIGTERM in sigs and signal.SIGKILL in sigs, steps[n]
        assert sigs.index(signal.SIGTERM) < sigs.index(signal.SIGKILL), steps[n]
        killed = [
            x for x in r.state.records() if x["status"] == "guard" and x["killed"]
        ]
        assert len(killed) == 1, steps[n]
        assert (r.state.root / "killed" / "b").exists(), steps[n]
        assert r.state.load_guard() is None, steps[n]


def test_missing_sample_keeps_target_until_scope_gone(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", GIB, 1)
    r.run("b", 3 * GIB, 2)
    r.poll(LOW)
    r.guard.poll(OK, {"a": GIB})
    assert r.state.load_guard() is not None
    r.end("b")
    r.poll(OK)
    assert r.state.load_guard() is None


def test_ack_above_floor_does_not_start_kill_timer(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.cg.auto_ack = False
    r.run("a", GIB, 1)
    r.run("b", 3 * GIB, 2)
    r.poll(LOW)
    r.cg.ack("b")
    r.clock.sleep(5)
    r.poll(OK)
    assert r.state.load_guard()["below_since"] is None
    r.clock.sleep(100)
    r.poll(LOW)
    r.clock.sleep(29)
    r.poll(LOW)
    assert ("sig", 111, signal.SIGTERM) not in r.log
    r.clock.sleep(1)
    r.poll(LOW)
    assert ("sig", 111, signal.SIGTERM) in r.log


def test_failed_sigkill_keeps_deadline_and_retries(tmp_path: Path) -> None:
    r = kill_rig(tmp_path)
    r.clock.sleep(30)
    r.poll(LOW)
    r.clock.sleep(30)
    r.send_failures = 1

    def deny(run_id: str) -> None:
        raise PermissionError

    r.cg.kill = deny  # type: ignore[method-assign]
    r.poll(LOW)
    assert r.state.load_guard()["phase"] == "terminating"
    assert ("sig", 111, signal.SIGKILL) not in r.log
    r.clock.sleep(2)
    r.poll(LOW)
    assert ("sig", 111, signal.SIGKILL) in r.log
    assert r.state.load_guard() is None


def test_sigkill_falls_back_to_cgroup_kill(tmp_path: Path) -> None:
    r = kill_rig(tmp_path)
    r.clock.sleep(30)
    r.poll(LOW)
    r.clock.sleep(30)
    r.send_failures = 1
    r.poll(LOW)
    assert (r.root / "memrun-b.scope" / "cgroup.kill").read_text() == "1"
    assert r.state.load_guard() is None


def test_malformed_guard_state_is_not_overwritten(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    r = Rig(tmp_path)
    r.run("a", 3 * GIB, 1)
    r.state.root.mkdir(parents=True, exist_ok=True)
    r.state.guard_file.write_text("{not json")
    r.poll(LOW)
    assert r.state.guard_file.read_text() == "{not json"
    assert r.log == []
    assert r.state.paused.exists()
    assert (r.state.root / "reports" / "guard-state.md").exists()
    assert "guard" in capsys.readouterr().err


def test_unreadable_guard_state_is_an_error_not_missing(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", 3 * GIB, 1)
    r.state.guard_file.mkdir(parents=True)
    r.poll(LOW)
    assert r.log == [] and r.state.paused.exists()


def test_missing_guard_state_is_no_state(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", GIB, 1)
    r.poll(OK)
    assert r.state.load_guard() is None and not r.state.paused.exists()


def test_save_guard_is_atomic_and_durable(tmp_path: Path) -> None:
    st = State(tmp_path)
    st.save_guard({"x": 1})
    assert st.load_guard() == {"x": 1}
    assert not list(tmp_path.glob("*.tmp"))


def test_pidfd_other_errors_are_delivery_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def deny(pid: int) -> int:
        raise PermissionError

    monkeypatch.setattr(os, "pidfd_open", deny)
    assert pidfd_signal(1, signal.SIGTERM, lambda: True) is False

    def gone(pid: int) -> int:
        raise ProcessLookupError

    monkeypatch.setattr(os, "pidfd_open", gone)
    assert pidfd_signal(1, signal.SIGTERM, lambda: True) is True
