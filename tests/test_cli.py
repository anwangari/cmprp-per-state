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
