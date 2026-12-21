import contextlib
import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from memrun.config import ConfigError, load_config
from memrun.meminfo import available_bytes

from cmprp.locks import HighLockBusy, StateDirError, high_lock, state_dir, try_lock

ROOT = Path(__file__).resolve().parents[1]


def test_shipped_config_values() -> None:
    cfg = load_config(ROOT / "config" / "memory.toml")
    assert (cfg.total_gb, cfg.admit_min_gb, cfg.high_peak_gb) == (16, 2, 6)
    assert (cfg.kill_floor_gb, cfg.poll_seconds, cfg.grace_seconds) == (0.5, 2, 30)


def test_shipped_config_has_exactly_six_keys() -> None:
    import tomllib

    data = tomllib.loads((ROOT / "config" / "memory.toml").read_text())
    assert set(data) == {
        "total_gb",
        "admit_min_gb",
        "high_peak_gb",
        "kill_floor_gb",
        "poll_seconds",
        "grace_seconds",
    }


def test_missing_key_names_the_key(tmp_path: Path) -> None:
    p = tmp_path / "m.toml"
    p.write_text("total_gb = 16\n")
    with pytest.raises(ConfigError) as exc:
        load_config(p)
    assert exc.value.key == "admit_min_gb"


def test_meminfo_kb_to_bytes(tmp_path: Path) -> None:
    p = tmp_path / "meminfo"
    p.write_text("MemTotal: 100 kB\nMemAvailable:    2048 kB\n")
    assert available_bytes(p) == 2048 * 1024


def test_meminfo_without_field_fails(tmp_path: Path) -> None:
    p = tmp_path / "meminfo"
    p.write_text("MemTotal: 100 kB\n")
    with pytest.raises(ValueError):
        available_bytes(p)


def test_high_lock_busy_while_held(tmp_path: Path) -> None:
    with (
        high_lock(tmp_path, env={}),
        pytest.raises(HighLockBusy),
        high_lock(tmp_path, env={}),
    ):
        pass
    with high_lock(tmp_path, env={}):
        pass


def test_high_lock_skipped_under_memrun(tmp_path: Path) -> None:
    fd = try_lock(tmp_path / "high.lock")
    assert fd is not None
    with high_lock(tmp_path, env={"MEMRUN_RUN_ID": "abc"}):
        pass
    with pytest.raises(HighLockBusy), high_lock(tmp_path, env={}):
        pass
    os.close(fd)


def test_lock_fds_non_inheritable(tmp_path: Path) -> None:
    fd = try_lock(tmp_path / "guard.lock")
    assert fd is not None
    assert os.get_inheritable(fd) is False
    os.close(fd)


def test_child_does_not_keep_locks_after_parent_exits(tmp_path: Path) -> None:
    code = textwrap.dedent(
        f"""
        import subprocess
        from pathlib import Path
        from cmprp.locks import try_lock
        d = Path({str(tmp_path)!r})
        assert try_lock(d / "high.lock") is not None
        assert try_lock(d / "guard.lock") is not None
        quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(subprocess.Popen(["sleep", "30"], close_fds=False, **quiet).pid)
        """
    )
    out = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True, text=True
    )
    child = int(out.stdout.strip())
    try:
        for name in ("high.lock", "guard.lock"):
            fd = try_lock(tmp_path / name)
            assert fd is not None, f"{name} still held by child"
            os.close(fd)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(child, signal.SIGKILL)


def test_second_process_gets_busy(tmp_path: Path) -> None:
    code = (
        "import sys;from pathlib import Path;"
        "from cmprp.locks import high_lock, HighLockBusy\n"
        "try:\n"
        f"    with high_lock(Path({str(tmp_path)!r}), env={{}}): pass\n"
        "except HighLockBusy: sys.exit(7)\n"
    )
    with high_lock(tmp_path, env={}):
        assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 7
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


def test_state_dir_is_main_checkout_root(tmp_path: Path) -> None:
    def fake_run(*a, **k):
        return subprocess.CompletedProcess(a, 0, stdout="/main/repo/.git\n")

    assert state_dir(tmp_path, run=fake_run) == Path("/main/repo/.memrun")


def test_state_dir_without_git_is_an_error(tmp_path: Path) -> None:
    def fail(*a, **k):
        raise subprocess.CalledProcessError(128, "git")

    with pytest.raises(StateDirError):
        state_dir(tmp_path, run=fail)


def test_state_dir_ignores_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MEMRUN_STATE_DIR", str(tmp_path / "elsewhere"))
    assert state_dir(ROOT) != tmp_path / "elsewhere"


def test_state_dir_worktree_real_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = tmp_path / "main"
    main.mkdir()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{name}_NAME", "t")
        monkeypatch.setenv(f"GIT_{name}_EMAIL", "t@t")
    for cmd in (
        ["git", "init", "-q", "-b", "main"],
        ["git", "commit", "-q", "--allow-empty", "-m", "x"],
        ["git", "worktree", "add", "-q", "-b", "wt", str(tmp_path / "wt")],
    ):
        subprocess.run(cmd, cwd=main, check=True, capture_output=True)
    assert state_dir(tmp_path / "wt") == main / ".memrun"
