import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

import pytest
from memrun import tracker
from memrun.cli import main
from memrun_fakes import (
    CFG,
    GIB,
    MIB,
    FakeLauncher,
    add_scope,
    make_deps,
    set_frozen,
    write_meminfo,
)
from test_memrun_tracker_admission import rec


def lines(deps) -> list[dict]:
    return deps.state.records()


def run(deps, *argv: str) -> int:
    return main(list(argv), deps=deps)


def test_help_lists_options(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as e:
        main(["--help"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    flags = set(re.findall(r"--[a-z][a-z-]*", out))
    assert flags == {
        "--wait",
        "--no-wait",
        "--key",
        "--issue",
        "--role",
        "--provider",
        "--help",
    }


@pytest.mark.parametrize(
    "argv",
    [
        ["--wait", "--no-wait", "--key", "k", "--", "true"],
        ["--", "true"],
        ["--key", "k"],
        ["--key", "k", "--"],
    ],
)
def test_bad_usage_exits_2(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as e:
        main(argv)
    assert e.value.code == 2


def test_launch_argv_no_memory_max(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, ids=["abc"])
    assert run(deps, "--key", "k", "--", "echo", "hi") == 0
    argv, env = deps.launch.calls[0]
    assert argv[:9] == [
        "systemd-run",
        "--user",
        "--scope",
        "--slice=memrun.slice",
        "-p",
        "MemoryAccounting=yes",
        "--unit=memrun-abc",
        "--expand-environment=no",
        "--",
    ]
    assert argv[9:] == ["echo", "hi"]
    assert not any("MemoryMax" in a for a in argv)
    assert env["MEMRUN_RUN_ID"] == "abc"


@pytest.mark.parametrize("code", [0, 1, 3])
def test_exit_code_passthrough(tmp_path: Path, code: int) -> None:
    deps = make_deps(tmp_path)
    deps.launch = FakeLauncher(deps.cgroup_root, returncode=code)
    assert run(deps, "--key", "k", "--", "x") == code
    (line,) = lines(deps)
    assert (line["status"], line["exit"], line["killed"]) == ("done", code, False)


def test_not_admitted_no_wait_exits_75(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, available=2 * GIB - MIB)
    assert run(deps, "--key", "k", "--no-wait", "--", "x") == 75
    assert deps.launch.calls == []
    (line,) = lines(deps)
    assert (line["status"], line["exit"]) == ("not_started", 75)


def test_default_is_no_wait(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, available=0)
    assert run(deps, "--key", "k", "--", "x") == 75
    assert deps.clock.sleeps == []


def test_paused_returns_75(tmp_path: Path) -> None:
    deps = make_deps(tmp_path)
    deps.state.pause()
    assert run(deps, "--key", "k", "--", "x") == 75
    assert lines(deps)[0]["status"] == "not_started"


def test_wait_polls_until_admitted(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, available=0)
    n = {"i": 0}
    real_sleep = deps.clock.sleep

    def sleep(s: float) -> None:
        real_sleep(s)
        n["i"] += 1
        if n["i"] == 3:
            (tmp_path / "meminfo").write_text("MemAvailable: 8388608 kB\n")

    deps.clock.sleep = sleep
    assert run(deps, "--key", "k", "--wait", "--", "x") == 0
    assert deps.clock.sleeps[:3] == [2, 2, 2]
    assert len(deps.launch.calls) == 1


def test_record_fields_and_peak(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, ids=["rid"])
    deps.launch = FakeLauncher(
        deps.cgroup_root, polls=3, currents=[100 * MIB, 300 * MIB, 200 * MIB]
    )
    run(deps, "--key", "extract", "--issue", "10", "--role", "builder",
        "--provider", "codex", "--", "codex", "exec")  # fmt: skip
    (line,) = lines(deps)
    assert list(line) == list(rec("k", "done"))
    assert line["run_id"] == "rid" and line["key"] == "extract"
    assert (line["issue"], line["role"], line["provider"]) == (10, "builder", "codex")
    assert line["cmd"] == "codex exec"
    assert line["peak_mb"] == 300
    assert line["class"] == "normal"
    assert line["started"] < line["ended"] or line["started"] == line["ended"]
    assert "T" in line["started"]
    assert deps.state.active() == {}


def test_polls_every_poll_seconds(tmp_path: Path) -> None:
    deps = make_deps(tmp_path)
    deps.launch = FakeLauncher(deps.cgroup_root, polls=4)
    run(deps, "--key", "k", "--", "x")
    assert deps.clock.sleeps == [2, 2, 2, 2]


def test_high_run_holds_lock_until_exit(tmp_path: Path) -> None:
    from cmprp.locks import try_lock

    deps = make_deps(tmp_path, available=64 * GIB)
    deps.state.append(rec("k", "guard"))
    held = {}

    def on_poll(n: int) -> None:
        fd = try_lock(deps.state.high_lock)
        held[n] = fd is None
        if fd is not None:
            os.close(fd)

    base = FakeLauncher(deps.cgroup_root, polls=1)

    def launch(argv, env):
        proc = base(argv, env)
        proc.on_poll = on_poll
        return proc

    deps.launch = launch
    assert run(deps, "--key", "k", "--", "x") == 0
    assert held[1] is True
    fd = try_lock(deps.state.high_lock)
    assert fd is not None
    assert tracker.read(deps.state.runs)[-1]["class"] == "high"


def test_guard_killed_run_exits_137(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, ids=["kid"])
    base = FakeLauncher(deps.cgroup_root, returncode=-15, polls=1)

    def launch(argv, env):
        deps.state.mark_killed("kid")
        return base(argv, env)

    deps.launch = launch
    assert run(deps, "--key", "k", "--", "x") == 137
    (line,) = lines(deps)
    assert (line["status"], line["killed"], line["exit"]) == ("killed", True, 137)
    assert not (deps.state.root / "killed" / "kid").exists()


def test_missing_config_key_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = tmp_path / "m.toml"
    p.write_text("total_gb = 16\n")
    assert main(["--key", "k", "--", "x"], config_path=p) == 1
    assert "admit_min_gb" in capsys.readouterr().err


def test_state_is_json_lines(tmp_path: Path) -> None:
    deps = make_deps(tmp_path)
    run(deps, "--key", "k", "--", "x")
    for line in deps.state.runs.read_text().splitlines():
        json.loads(line)
    assert CFG.poll_seconds == 2


def test_signal_exit_normalised_to_shell_status(tmp_path: Path) -> None:
    deps = make_deps(tmp_path)
    deps.launch = FakeLauncher(deps.cgroup_root, returncode=-15)
    assert run(deps, "--key", "k", "--", "x") == 143
    (line,) = lines(deps)
    assert (line["status"], line["exit"], line["killed"]) == ("done", 143, False)


def test_paused_wait_returns_75_at_once(tmp_path: Path) -> None:
    deps = make_deps(tmp_path)
    deps.state.pause()
    assert run(deps, "--key", "k", "--wait", "--", "x") == 75
    assert deps.clock.sleeps == []
    assert lines(deps)[0]["status"] == "not_started"


def test_paused_keeps_high_class(tmp_path: Path) -> None:
    deps = make_deps(tmp_path)
    deps.state.append(rec("k", "guard"))
    deps.state.pause()
    run(deps, "--key", "k", "--", "x")
    assert lines(deps)[-1]["class"] == "high"


def test_peak_is_max_observed(tmp_path: Path) -> None:
    deps = make_deps(tmp_path)
    deps.launch = FakeLauncher(
        deps.cgroup_root, polls=2, currents=[400 * MIB, 100 * MIB]
    )
    run(deps, "--key", "k", "--", "x")
    assert lines(deps)[0]["peak_mb"] == 400


def test_holder_keeps_guarding_after_its_own_run_ends(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, ids=["a"])
    deps.state.append(rec("kb", "done", peak=1))
    deps.state.register("b", {"key": "kb", "started": 1})
    b = add_scope(deps.cgroup_root, "b", 3 * GIB)
    base = FakeLauncher(deps.cgroup_root, polls=2)

    def on_poll(n: int) -> None:
        if n == 1:
            write_meminfo(deps.meminfo, 100 * MIB)
        elif n == 2:
            set_frozen(b, True)
        else:
            shutil.rmtree(deps.cgroup_root / "memrun-a.scope")
            write_meminfo(deps.meminfo, 8 * GIB)

    def launch(argv, env):
        proc = base(argv, env)
        proc.on_poll = on_poll
        return proc

    deps.launch = launch
    assert run(deps, "--key", "k", "--", "x") == 0
    assert (b / "cgroup.freeze").read_text() == "0"
    assert not deps.state.guard_file.exists() and not deps.state.paused.exists()
    assert set(deps.state.active()) == {"b"}
    assert [r["status"] for r in lines(deps)] == ["done", "guard", "done"]


def test_exception_removes_active_file(tmp_path: Path) -> None:
    deps = make_deps(tmp_path)
    base = FakeLauncher(deps.cgroup_root, polls=5)

    def boom(n: int) -> None:
        raise KeyboardInterrupt

    def launch(argv, env):
        proc = base(argv, env)
        proc.on_poll = boom
        return proc

    deps.launch = launch
    with pytest.raises(KeyboardInterrupt):
        run(deps, "--key", "k", "--", "x")
    assert deps.state.active() == {}


SIGTERM_SCRIPT = """
import sys
from pathlib import Path
sys.path[:0] = [sys.argv[2]]
from memrun.cli import install_signal_handlers
from memrun.clock import SystemClock
from memrun.runner import Job, run
from memrun_fakes import FakeLauncher, make_deps
deps = make_deps(Path(sys.argv[1]))
deps.clock = SystemClock()
deps.launch = FakeLauncher(deps.cgroup_root, polls=10**9)
install_signal_handlers()
run(Job("k", None, None, None, ["x"], False), deps)
"""


def test_sigterm_to_memrun_removes_active_file(tmp_path: Path) -> None:
    tests = str(Path(__file__).parent)
    p = subprocess.Popen([sys.executable, "-c", SIGTERM_SCRIPT, str(tmp_path), tests])
    active = tmp_path / "state" / "active"
    try:
        for _ in range(500):
            if list(active.glob("*.json")):
                break
            time.sleep(0.01)
        assert list(active.glob("*.json"))
        p.send_signal(signal.SIGTERM)
        assert p.wait(timeout=10) == 128 + signal.SIGTERM
    finally:
        p.kill()
        p.wait()
    assert not list(active.glob("*.json"))


def test_startup_prunes_active_files_of_dead_runs(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, ids=["new"])
    dead = subprocess.Popen(["true"])
    dead.wait()
    deps.state.register("stale", {"key": "k", "started": 1, "pid": dead.pid})
    deps.state.register("live", {"key": "k", "started": 1, "pid": os.getpid()})
    deps.state.register("scoped", {"key": "k", "started": 1, "pid": dead.pid})
    add_scope(deps.cgroup_root, "scoped", GIB)
    assert run(deps, "--key", "k", "--", "x") == 0
    assert set(deps.state.active()) == {"live", "scoped"}


def test_active_file_records_memrun_pid(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, ids=["me"])
    seen = {}
    base = FakeLauncher(deps.cgroup_root)

    def launch(argv, env):
        seen.update(deps.state.active())
        return base(argv, env)

    deps.launch = launch
    run(deps, "--key", "k", "--", "x")
    assert seen["me"]["pid"] == os.getpid()


def test_leftover_guard_state_halts_before_launch(tmp_path: Path) -> None:
    deps = make_deps(tmp_path)
    deps.state.save_guard({"run_id": "old", "action": "freezing"})
    assert run(deps, "--key", "k", "--", "x") == 75
    assert deps.launch.calls == []
    assert deps.state.paused.exists()
    report = (deps.state.root / "reports" / "guard-halted.md").read_text()
    assert "interrupted" in report and "old" in report
    assert lines(deps)[-1]["status"] == "not_started"


@pytest.mark.parametrize("busy_high", [False, True], ids=["low-memory", "busy-high"])
@pytest.mark.parametrize(
    ("mode", "dies_on_retry"),
    [("--wait", False), ("--wait", True), ("--no-wait", False)],
)
def test_denied_admission_halts_for_dead_guard(
    tmp_path: Path, busy_high: bool, mode: str, dies_on_retry: bool
) -> None:
    from cmprp.locks import high_lock, try_lock

    deps = make_deps(tmp_path, available=16 * GIB if busy_high else GIB)
    state = deps.state
    scope = add_scope(deps.cgroup_root, "old", GIB, frozen=True)
    (scope / "cgroup.freeze").write_text("1")
    state.save_guard({"run_id": "old", "action": "frozen"})
    saved = state.guard_file.read_bytes()
    deps.signal = lambda *_: pytest.fail("signalled frozen run")
    fake_sleep = deps.clock.sleep

    with ExitStack() as stack:
        if busy_high:
            state.append(rec("k", "guard"))
            stack.enter_context(high_lock(state.root, env={}))
        before = len(lines(deps))
        holder = stack.enter_context(ExitStack())
        if dies_on_retry:
            fd = try_lock(state.guard_lock)
            assert fd is not None
            holder.callback(os.close, fd)

        def sleep(seconds: float) -> None:
            assert dies_on_retry and not deps.clock.sleeps, "slept after guard died"
            assert not state.paused.exists()
            fake_sleep(seconds)
            holder.close()

        deps.clock.sleep = sleep
        assert run(deps, mode, "--key", "k", "--", "x") == 75

    assert deps.clock.sleeps == ([CFG.poll_seconds] if dies_on_retry else [])
    assert deps.launch.calls == []
    (line,) = lines(deps)[before:]
    assert (line["status"], line["exit"], line["killed"]) == ("not_started", 75, False)
    assert state.paused.exists()
    assert "old" in (state.root / "reports" / "guard-halted.md").read_text()
    assert state.guard_file.read_bytes() == saved
    assert (scope / "cgroup.freeze").read_text() == "1"
    assert not (scope / "cgroup.kill").exists()
    fd = try_lock(state.guard_lock)
    assert fd is not None
    os.close(fd)


def test_live_holder_state_does_not_block_launch(tmp_path: Path) -> None:
    from cmprp.locks import try_lock

    deps = make_deps(tmp_path)
    deps.state.save_guard({"run_id": "other", "action": "freezing"})
    held = try_lock(deps.state.guard_lock)
    try:
        assert run(deps, "--key", "k", "--", "x") == 0
    finally:
        assert held is not None
        os.close(held)
    assert not deps.state.paused.exists()


def test_wait_rechecks_leftover_state_before_launch(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, available=GIB)
    real_sleep = deps.clock.sleep

    def sleep(seconds: float) -> None:
        real_sleep(seconds)
        deps.state.save_guard({"run_id": "dead", "action": "freezing"})
        write_meminfo(deps.meminfo, 8 * GIB)

    deps.clock.sleep = sleep  # type: ignore[method-assign]
    assert run(deps, "--wait", "--key", "k", "--", "x") == 75
    assert deps.launch.calls == []
    assert deps.state.paused.exists()
    assert "dead" in (deps.state.root / "reports" / "guard-halted.md").read_text()


def test_guard_dying_during_admission_blocks_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import memrun.runner

    from cmprp.locks import try_lock

    deps = make_deps(tmp_path, available=64 * GIB)
    deps.state.append(rec("k", "guard"))
    real = memrun.runner.admit

    def admit_as_guard_dies(*args, **kwargs):
        deps.state.save_guard({"run_id": "dead", "action": "terminating"})
        return real(*args, **kwargs)

    monkeypatch.setattr(memrun.runner, "admit", admit_as_guard_dies)
    assert run(deps, "--key", "k", "--", "x") == 75
    assert deps.launch.calls == []
    assert deps.state.paused.exists()
    assert "dead" in (deps.state.root / "reports" / "guard-halted.md").read_text()
    fd = try_lock(deps.state.high_lock)
    assert fd is not None
    os.close(fd)


def test_no_scope_scan_without_guard_state(tmp_path: Path) -> None:
    from memrun.cgroups import Cgroups
    from memrun.guard import Guard

    deps = make_deps(tmp_path)

    class Counting(Cgroups):
        scans = 0

        def scopes(self) -> dict[str, int]:
            Counting.scans += 1
            return super().scopes()

    guard = Guard(deps.state, CFG, Counting(deps.cgroup_root), deps.clock)
    guard.preflight()
    assert Counting.scans == 0
    deps.state.save_guard({"run_id": "dead", "action": "freezing"})
    guard.preflight()
    assert Counting.scans == 1 and deps.state.paused.exists()
