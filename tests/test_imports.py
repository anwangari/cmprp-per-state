import importlib

import pytest

MODULES = ["fetch", "extract", "evidence", "build", "gate", "release", "config"]


def test_import_package() -> None:
    importlib.import_module("cmprp")


@pytest.mark.parametrize("name", MODULES)
def test_import_stage(name: str) -> None:
    importlib.import_module(f"cmprp.{name}")
