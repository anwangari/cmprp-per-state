import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from memrun.admission import admit
from memrun.cgroups import Cgroups, default_root
from memrun.guard import Guard, choose_culprit
from memrun.procs import pidfd_signal
from memrun.state import State
from memrun_fakes import CFG, GIB, MIB, FakeClock, add_scope, set_frozen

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

    def kill(self, run_id: str) -> None:
        self.log.append(("kill", run_id))
        super().kill(run_id)


class Crash(BaseException):
    """Stands in for the holder process dying: not caught by the guard."""


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.state = State(tmp_path / "state")
        self.root = tmp_path / "cg"
        self.root.mkdir(parents=True)
        self.clock = FakeClock()
        self.log: list[tuple] = []
        self.cg = LoggingCgroups(self.root, self.log)
        self.send_ok = True
        self.guard = self.new_guard()

    def new_guard(self) -> Guard:
        def send(pid: int, sig: int, verify) -> bool:
            if not self.send_ok:
                return False
            self.log.append(("sig", pid, sig))
            return True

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

    def halt_report(self) -> str:
        return (self.state.root / "reports" / "guard-halted.md").read_text()

    def frozen(self, run_id: str) -> bool:
        return self.cg.is_frozen(run_id)


LOW = 100 * MIB
OK = 4 * GIB


def test_no_action_above_floor(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", GIB, 1)
    r.poll(OK)
    assert r.log == [] and not r.state.paused.exists()
    assert not r.state.guard_file.exists()


def test_freeze_culprit_writes_state(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", GIB, 1)
    s = r.run("b", 3 * GIB, 2)
    r.poll(LOW)
    assert r.log == [("freeze", "b")]
    assert (s / "cgroup.freeze").read_text().strip() == "1"
    assert not r.state.paused.exists()
    last = r.state.records()[-1]
    assert (last["status"], last["key"], last["killed"]) == ("guard", "k", False)
    report = (r.state.root / "reports" / "b.md").read_text()
    assert len(report.splitlines()) <= 10
    for word in ("run_id", "key", "issue", "frozen", "MemAvailable",
                 "memory.current", "growth"):  # fmt: skip
        assert word in report


def test_intent_precedes_freeze_outcome_follows_ack(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.cg.auto_ack = False
    r.run("a", 3 * GIB, 1)
    seen = {}
    real = r.cg.freeze

    def spy(run_id: str) -> None:
        seen["guard"] = r.state.guard_file.exists()
        real(run_id)

    r.cg.freeze = spy  # type: ignore[method-assign]
    r.poll(LOW)
    assert seen == {"guard": True}
    assert r.state.records() == []
    assert not (r.state.root / "reports" / "a.md").exists()
    r.cg.ack("a")
    r.poll(LOW)
    assert r.state.records()[-1]["killed"] is False
    assert "action: frozen" in (r.state.root / "reports" / "a.md").read_text()
    assert not r.state.paused.exists()


def test_unconfirmed_freeze_halts_without_signals(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.cg.auto_ack = False
    r.run("a", GIB, 1)
    r.run("b", 3 * GIB, 2)
    r.poll(LOW)
    r.clock.sleep(29)
    r.poll(LOW)
    assert not r.state.paused.exists()
    r.clock.sleep(1)
    r.poll(LOW)
    assert r.log == [("freeze", "b")]
    assert r.state.records() == []
    assert_halted(r, "b", "not confirmed")


def test_unconfirmed_freeze_halts_even_if_memory_recovered(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.cg.auto_ack = False
    r.run("a", 3 * GIB, 1)
    r.poll(LOW)
    r.clock.sleep(30)
    r.poll(OK)
    assert ("thaw", "a") not in r.log
    assert r.state.guard_file.exists()
    assert_halted(r, "a", "not confirmed")


def test_lock_open_error_halts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import memrun.guard

    r = Rig(tmp_path)
    r.run("a", 3 * GIB, 1)

    def deny(path: Path) -> int:
        raise PermissionError("guard.lock")

    monkeypatch.setattr(memrun.guard, "try_lock", deny)
    r.poll(LOW)
    assert r.log == []
    monkeypatch.undo()
    assert_halted(r, "guard.lock")


def test_kill_row_keeps_metadata_after_runner_unregisters(tmp_path: Path) -> None:
    r = kill_rig(tmp_path)
    real = r.cg.thaw

    def thaw_and_exit(run_id: str) -> None:
        real(run_id)
        r.state.unregister(run_id)

    r.cg.thaw = thaw_and_exit  # type: ignore[method-assign]
    r.clock.sleep(30)
    r.poll(LOW)
    row = r.state.records()[-1]
    assert (row["killed"], row["key"], row["issue"]) == (True, "k", 1)
    assert "issue: 1" in (r.state.root / "reports" / "b.md").read_text()


def test_kill_timer_starts_at_freeze_ack(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.cg.auto_ack = False
    r.run("a", GIB, 1)
    r.run("b", 3 * GIB, 2)
    r.poll(LOW)
    r.clock.sleep(20)
    r.cg.ack("b")
    r.poll(LOW)
    r.clock.sleep(29)
    r.poll(LOW)
    assert ("sig", 111, signal.SIGTERM) not in r.log
    r.clock.sleep(1)
    r.poll(LOW)
    assert ("sig", 111, signal.SIGTERM) in r.log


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
    assert r.guard.busy
    r.poll(OK)
    assert r.log == [("freeze", "a"), ("thaw", "a")]
    assert not r.state.guard_file.exists() and not r.guard.busy


def test_recovery_thaws_and_resumes_admissions_without_operator(
    tmp_path: Path,
) -> None:
    r = Rig(tmp_path)
    r.run("a", GIB, 1)
    r.run("b", 3 * GIB, 2)
    r.poll(LOW)
    r.poll(GIB)
    r.clock.sleep(600)
    r.poll(GIB)
    assert r.log == [("freeze", "b")]
    assert not admit(r.state, CFG, GIB, "new").admitted
    r.poll(2 * GIB)
    assert r.log == [("freeze", "b"), ("thaw", "b")]
    assert not r.state.guard_file.exists() and not r.state.paused.exists()
    assert admit(r.state, CFG, 2 * GIB, "new").admitted


def kill_rig(tmp_path: Path) -> Rig:
    r = Rig(tmp_path)
    r.run("a", GIB, 1)
    r.run("b", 3 * GIB, 2)
    r.poll(LOW)
    return r


def test_kill_order_term_thaw_then_cgroup_kill(tmp_path: Path) -> None:
    r = kill_rig(tmp_path)
    r.clock.sleep(29)
    r.poll(LOW)
    assert r.log == [("freeze", "b")]
    r.clock.sleep(1)
    r.poll(LOW)
    assert r.log[1:] == [("sig", 111, signal.SIGTERM), ("thaw", "b")]
    assert (r.state.root / "killed" / "b").exists()
    assert "action: killed" in (r.state.root / "reports" / "b.md").read_text()
    assert r.state.records()[-1]["killed"] is True
    r.clock.sleep(29)
    r.poll(LOW)
    assert ("kill", "b") not in r.log
    r.clock.sleep(1)
    r.poll(LOW)
    assert r.log[-1] == ("kill", "b")
    assert (r.root / "memrun-b.scope" / "cgroup.kill").read_text() == "1"
    assert not r.state.guard_file.exists() and not r.guard.busy
    assert not (r.state.root / "reports" / "guard-halted.md").exists()


def test_target_exit_after_sigterm_ends_action(tmp_path: Path) -> None:
    r = kill_rig(tmp_path)
    r.clock.sleep(30)
    r.poll(LOW)
    r.end("b")
    r.poll(LOW)
    assert ("kill", "b") not in r.log
    assert not r.state.guard_file.exists() and not r.guard.busy


def test_recovery_resets_kill_timer(tmp_path: Path) -> None:
    r = kill_rig(tmp_path)
    r.clock.sleep(20)
    r.poll(LOW)
    r.clock.sleep(5)
    r.poll(GIB)
    r.clock.sleep(20)
    r.poll(LOW)
    r.clock.sleep(20)
    r.poll(LOW)
    assert r.log == [("freeze", "b")]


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


def test_unsampled_target_halts(tmp_path: Path) -> None:
    r = kill_rig(tmp_path)
    r.guard.poll(OK, {"a": GIB})
    assert_halted(r, "b", "memory")


def test_target_gone_ends_action(tmp_path: Path) -> None:
    r = kill_rig(tmp_path)
    r.end("b")
    r.poll(OK)
    assert not r.guard.busy and not r.state.guard_file.exists()
    assert not r.state.paused.exists()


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


# Halt: anything unexpected pauses admissions, reports, releases the lock.


def assert_halted(r: Rig, *words: str) -> None:
    assert r.state.paused.exists()
    fd = try_lock(r.state.guard_lock)
    assert fd is not None
    os.close(fd)
    text = r.halt_report()
    assert "operator action needed" in text
    for w in words:
        assert w in text
    assert len(text.splitlines()) <= 10
    assert not r.guard.busy


def keep_polling(r: Rig) -> None:
    for avail in (OK, LOW, LOW, OK, LOW):
        r.clock.sleep(31)
        r.poll(avail)


def test_crash_mid_freeze_successor_halts_and_leaves_frozen(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", GIB, 1)
    r.run("b", 3 * GIB, 2)
    real = r.cg.freeze

    def freeze_then_die(run_id: str) -> None:
        real(run_id)
        raise Crash

    r.cg.freeze = freeze_then_die  # type: ignore[method-assign]
    with pytest.raises(Crash):
        r.poll(LOW)
    r.new_holder()
    r.end("a")
    keep_polling(r)
    assert r.log == [("freeze", "b")]
    assert r.frozen("b")
    assert_halted(r, "interrupted", "freezing b")


def test_crash_before_freeze_successor_halts(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", 3 * GIB, 1)

    def die(run_id: str) -> None:
        raise Crash

    r.cg.freeze = die  # type: ignore[method-assign]
    with pytest.raises(Crash):
        r.poll(LOW)
    r.new_holder()
    keep_polling(r)
    assert r.log == []
    assert_halted(r, "interrupted", "a")


def test_crash_mid_terminate_successor_halts(tmp_path: Path) -> None:
    r = kill_rig(tmp_path)
    r.clock.sleep(30)
    r.cg.thaw = lambda run_id: (_ for _ in ()).throw(Crash())  # type: ignore[method-assign]
    with pytest.raises(Crash):
        r.poll(LOW)
    r.new_holder()
    keep_polling(r)
    assert r.log == [("freeze", "b"), ("sig", 111, signal.SIGTERM)]
    assert r.frozen("b")
    assert_halted(r, "interrupted", "terminating b")


def test_successor_halts_on_frozen_scope_without_state(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    s = r.run("a", 3 * GIB, 1)
    set_frozen(s, True)
    r.poll(LOW)
    assert r.log == []
    assert_halted(r, "a", "frozen")


def test_leftover_state_is_noticed_above_floor(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", GIB, 1)
    r.state.save_guard({"run_id": "a", "action": "freeze"})
    r.poll(OK)
    assert_halted(r, "interrupted", "a")


@pytest.mark.parametrize("bad", ["{not json", "", "{}", "[]"])
def test_bad_guard_state_halts_and_is_kept(tmp_path: Path, bad: str) -> None:
    r = Rig(tmp_path)
    r.run("a", 3 * GIB, 1)
    r.state.root.mkdir(parents=True, exist_ok=True)
    r.state.guard_file.write_text(bad)
    r.poll(LOW)
    assert r.log == []
    assert r.state.guard_file.read_text() == bad
    assert_halted(r)


def test_unreadable_guard_state_halts(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", 3 * GIB, 1)
    r.state.guard_file.mkdir(parents=True)
    r.poll(LOW)
    assert r.log == []
    assert_halted(r)


def test_failed_sigterm_halts_and_leaves_frozen(tmp_path: Path) -> None:
    r = kill_rig(tmp_path)
    r.clock.sleep(30)
    r.send_ok = False
    r.poll(LOW)
    assert r.log == [("freeze", "b")]
    assert r.frozen("b")
    assert_halted(r, "b", "SIGTERM")
    assert r.state.guard_file.exists()
    assert [x["killed"] for x in r.state.records()] == [False]
    assert "action: frozen" in (r.state.root / "reports" / "b.md").read_text()
    assert not (r.state.root / "killed" / "b").exists()
    r.send_ok = True
    keep_polling(r)
    assert r.log == [("freeze", "b")]


def test_halted_guard_waits_for_operator_then_resumes(tmp_path: Path) -> None:
    r = kill_rig(tmp_path)
    r.clock.sleep(30)
    r.send_ok = False
    r.poll(LOW)
    r.send_ok = True
    r.poll(LOW)
    assert r.log == [("freeze", "b")]
    r.cg.thaw("b")
    r.state.guard_file.unlink()
    r.state.paused.unlink()
    r.poll(LOW)
    assert r.log[-1] == ("freeze", "b") and len(r.log) == 3


def test_unreadable_procs_halts(tmp_path: Path) -> None:
    r = kill_rig(tmp_path)
    r.clock.sleep(30)

    def deny(run_id: str) -> list[int]:
        raise PermissionError("cgroup.procs")

    r.cg.procs = deny  # type: ignore[method-assign]
    r.poll(LOW)
    assert ("thaw", "b") not in r.log and r.frozen("b")
    assert_halted(r, "b")


def test_in_scope_read_failure_raises(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", GIB, 1)
    assert r.guard.in_scope("a", 111) is True
    assert r.guard.in_scope("a", 222) is False
    assert r.guard.in_scope("gone", 111) is False

    def deny(run_id: str) -> list[int]:
        raise PermissionError("cgroup.procs")

    r.cg.procs = deny  # type: ignore[method-assign]
    with pytest.raises(PermissionError):
        r.guard.in_scope("a", 111)


def test_failed_cgroup_kill_halts(tmp_path: Path) -> None:
    r = kill_rig(tmp_path)
    r.clock.sleep(30)
    r.poll(LOW)

    def deny(run_id: str) -> None:
        raise PermissionError("cgroup.kill")

    r.cg.kill = deny  # type: ignore[method-assign]
    r.clock.sleep(30)
    r.poll(LOW)
    assert_halted(r, "b", "cgroup.kill")
    assert r.state.guard_file.exists()


def test_unexpected_error_halts(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.run("a", 3 * GIB, 1)

    def broken(run_id: str) -> None:
        raise OSError("EIO")

    r.cg.freeze = broken  # type: ignore[method-assign]
    r.poll(LOW)
    assert_halted(r, "a", "EIO")


# Atomic state write and pidfd signalling.


def test_save_guard_is_atomic_and_durable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st = State(tmp_path)
    calls: list[tuple] = []
    real_open, real_replace, real_fsync = os.open, os.replace, os.fsync
    fds: dict[int, str] = {}

    def spy_open(path, flags, *a):
        fd = real_open(path, flags, *a)
        fds[fd] = str(path)
        if flags & (os.O_WRONLY | os.O_RDWR):
            calls.append(("write-open", str(path)))
        return fd

    def spy_replace(src, dst):
        calls.append(("replace", str(src), str(dst)))
        real_replace(src, dst)

    def spy_fsync(fd):
        calls.append(("fsync", fds.get(fd)))
        real_fsync(fd)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "replace", spy_replace)
    monkeypatch.setattr(os, "fsync", spy_fsync)
    st.save_guard({"x": 1})
    live = str(st.guard_file)
    assert ("write-open", live) not in calls
    replace = next(c for c in calls if c[0] == "replace")
    tmp = replace[1]
    assert replace[2] == live and tmp != live
    i = calls.index(replace)
    assert ("fsync", tmp) in calls[:i]
    assert ("fsync", str(tmp_path)) in calls[i:]
    assert json.loads(st.guard_file.read_text()) == {"x": 1}
    assert not list(tmp_path.glob("*.tmp"))


@pytest.fixture
def sleeper():
    proc = subprocess.Popen(["sleep", "30"])
    yield proc
    proc.kill()
    proc.wait()


def test_pidfd_signal_skips_unverified_pid(sleeper: subprocess.Popen) -> None:
    assert pidfd_signal(sleeper.pid, signal.SIGTERM, lambda: False) is True
    assert sleeper.poll() is None


def test_pidfd_signal_kills_verified_pid(sleeper: subprocess.Popen) -> None:
    assert pidfd_signal(sleeper.pid, signal.SIGTERM, lambda: True) is True
    assert sleeper.wait(timeout=5) == -signal.SIGTERM


def test_pidfd_verify_failure_is_delivery_failure(sleeper: subprocess.Popen) -> None:
    def broken() -> bool:
        raise PermissionError("cgroup.procs")

    assert pidfd_signal(sleeper.pid, signal.SIGTERM, broken) is False
    assert sleeper.poll() is None


def test_pidfd_signal_tolerates_vanished_pid() -> None:
    p = subprocess.Popen(["true"])
    p.wait()
    assert pidfd_signal(p.pid, signal.SIGTERM, lambda: True) is True


def test_pidfd_verify_runs_after_pidfd_open(
    sleeper: subprocess.Popen, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    real = os.pidfd_open

    def spy(pid: int) -> int:
        order.append("open")
        return real(pid)

    monkeypatch.setattr(os, "pidfd_open", spy)
    pidfd_signal(sleeper.pid, signal.SIGTERM, lambda: order.append("verify") is None)
    assert order == ["open", "verify"]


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
