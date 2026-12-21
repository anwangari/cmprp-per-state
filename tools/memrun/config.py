"""Thresholds from config/memory.toml (ADR-012)."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config" / "memory.toml"
GIB = 1024**3
MIB = 1024**2


class ConfigError(Exception):
    def __init__(self, key: str) -> None:
        super().__init__(f"missing config key: {key}")
        self.key = key


@dataclass(frozen=True)
class Config:
    total_gb: float
    admit_min_gb: float
    high_peak_gb: float
    kill_floor_gb: float
    poll_seconds: float
    grace_seconds: float


def load_config(path: Path = DEFAULT_PATH) -> Config:
    data = tomllib.loads(path.read_text())
    values = {}
    for field in Config.__dataclass_fields__:
        if field not in data:
            raise ConfigError(field)
        values[field] = data[field]
    return Config(**values)
