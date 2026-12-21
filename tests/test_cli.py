import subprocess
import sys

import pytest

COMMANDS = ["fetch", "extract", "build", "gate", "release", "eval"]


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "cmprp.cli", *args],
        capture_output=True,
        check=False,
        text=True,
    )


def test_help_lists_subcommands() -> None:
    result = run("--help")
    assert result.returncode == 0
    for name in COMMANDS:
        assert name in result.stdout


@pytest.mark.parametrize("name", COMMANDS)
def test_stub_not_implemented(name: str) -> None:
    result = run(name)
    assert result.returncode == 1
    assert f"{name}: not implemented" in result.stderr
