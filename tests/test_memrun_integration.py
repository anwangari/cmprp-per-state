import os
import subprocess
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("MEMRUN_INTEGRATION") != "1", reason="MEMRUN_INTEGRATION"
    ),
]


def test_true_in_real_scope(tmp_path: Path) -> None:
    from memrun import runner
    from memrun.cli import main

    state = tmp_path / "state"
    os.environ["MEMRUN_STATE_DIR"] = str(state)
    try:
        assert main(["--key", "integration", "--", "true"]) == 0
    finally:
        del os.environ["MEMRUN_STATE_DIR"]
    lines = (state / "runs.jsonl").read_text().splitlines()
    assert len(lines) == 1
    import json

    rec = json.loads(lines[0])
    assert (rec["status"], rec["exit"]) == ("done", 0)
    assert runner and subprocess
