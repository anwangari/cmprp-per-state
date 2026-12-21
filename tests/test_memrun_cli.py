import json
import os
import re
from pathlib import Path

import pytest
from memrun import tracker
from memrun.cli import main
from memrun_fakes import CFG, GIB, MIB, FakeLauncher, make_deps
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
