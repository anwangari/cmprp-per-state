import subprocess
import sys
from pathlib import Path

import pytest

COMMANDS = ["fetch", "extract", "build", "gate", "release", "eval"]


def run(*args: str) -> subprocess.CompletedProcess[str]:
    exe = Path(sys.executable).parent / "cmprp"
    assert exe.exists(), f"console script not installed: {exe}"
    return subprocess.run(
        [str(exe), *args],
        capture_output=True,
        check=False,
        text=True,
    )


def test_help_lists_subcommands() -> None:
    result = run("--help")
    assert result.returncode == 0
    for name in COMMANDS:
        assert name in result.stdout


@pytest.mark.parametrize(
    "name", [c for c in COMMANDS if c not in ("fetch", "eval", "build")]
)
def test_stub_not_implemented(name: str) -> None:
    result = run(name)
    assert result.returncode == 1
    assert f"{name}: not implemented" in result.stderr


@pytest.mark.parametrize(
    "value", [None, "", "2026-02-30", "20260401", "2026-W01-1", "4/1/2026", "today"]
)
def test_build_needs_a_valid_release_date(tmp_path: Path, value: str | None) -> None:
    output = tmp_path / "out"
    args = ["build", "--input", str(tmp_path), "--output", str(output)]
    args += ["--first-release"]
    if value is not None:
        args += ["--release-date", value]
    result = run(*args)
    assert result.returncode == 2
    assert "--release-date" in result.stderr
    assert result.stdout == ""
    assert not output.exists()


@pytest.mark.parametrize("last", [[], ["--first-release", "--previous", "last"]])
def test_build_needs_exactly_one_of_previous_and_first_release(
    tmp_path: Path, last: list[str]
) -> None:
    output = tmp_path / "out"
    args = ["build", "--input", str(tmp_path), "--output", str(output)]
    result = run(*args, "--release-date", "2026-04-01", *last)
    assert result.returncode == 2
    assert "--previous" in result.stderr and "--first-release" in result.stderr
    assert result.stdout == ""
    assert not output.exists()
