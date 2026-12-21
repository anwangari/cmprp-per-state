import os
from pathlib import Path

import pytest
from memrun.cgroups import Cgroups
from memrun.cli import main
from memrun.config import DEFAULT_PATH, load_config
from memrun.runner import default_deps

pytestmark = pytest.mark.skipif(
    os.environ.get("MEMRUN_INTEGRATION") != "1", reason="set MEMRUN_INTEGRATION=1"
)


class WatchingClock:
    """Real clock that records which scopes the monitor's root shows."""

    def __init__(self, inner, root: Path) -> None:
        self.inner, self.cg, self.seen = inner, Cgroups(root), set()

    def time(self) -> float:
        return self.inner.time()

    def sleep(self, seconds: float) -> None:
        self.inner.sleep(seconds)
        self.seen |= set(self.cg.scopes())


def test_scope_runs_under_monitored_root() -> None:
    deps = default_deps(load_config(DEFAULT_PATH))
    deps.clock = WatchingClock(deps.clock, deps.cgroup_root)
    before = len(deps.state.records())
    assert main(["--key", "integration", "--", "sleep", "3"], deps=deps) == 0
    new = [r for r in deps.state.records()[before:] if r["key"] == "integration"]
    assert len(new) == 1
    assert (new[0]["status"], new[0]["exit"]) == ("done", 0)
    assert new[0]["run_id"] in deps.clock.seen
