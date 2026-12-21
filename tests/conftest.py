import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture
def tmp_path() -> Iterator[Path]:
    """Private dir per test. pytest's shared basetemp is pruned by concurrent sessions."""
    with tempfile.TemporaryDirectory(prefix="cmprp-test-") as d:
        yield Path(d).resolve()
