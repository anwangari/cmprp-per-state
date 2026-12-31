"""Config: load settings."""

import ipaddress
import math
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

DEFAULT_LLM_PATH = Path(__file__).resolve().parents[2] / "config" / "llm.toml"


class ConfigError(Exception):
    """Lists every problem by key, never the value found there."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str
    api_key_env: str


@dataclass(frozen=True)
class Model:
    provider: Provider
    model: str
    output_mode: str
    max_tokens_field: str
    context_tokens: int
    max_output_tokens: int
    timeout_seconds: float
    input_usd_per_mtok: Decimal
    cached_input_usd_per_mtok: Decimal
    output_usd_per_mtok: Decimal

    @property
    def extracted_by(self) -> str:
        return f"{self.provider.name}/{self.model}"


@dataclass(frozen=True)
class LLMConfig:
    max_cost_usd: Decimal
    models: dict[str, Model]
    roles: dict[str, str]  # role to model alias


# Each check returns what is wrong, or None. The text never includes the value.


def _text(value: Any) -> str | None:
    ok = isinstance(value, str) and value.strip()
    return None if ok else "must be non-empty text"


def _one_of(*allowed: str) -> Callable[[Any], str | None]:
    return lambda value: (
        None if value in allowed else f"must be one of {', '.join(allowed)}"
    )


def _usd(value: Any) -> str | None:
    if type(value) not in (int, Decimal):
        return "must be a number"
    ok = Decimal(value).is_finite() and value >= 0
    return None if ok else "must be 0 or more"


def _seconds(value: Any) -> str | None:
    if type(value) not in (int, Decimal):
        return "must be a number"
    ok = Decimal(value).is_finite() and value > 0 and math.isfinite(float(value))
    return None if ok else "must be above 0"


def _tokens(value: Any) -> str | None:
    if type(value) is not int:
        return "must be a whole number"
    return None if value > 0 else "must be above 0"


def _env_name(value: Any) -> str | None:
    # A key pasted here by mistake must not pass: errors name this variable.
    ok = isinstance(value, str) and re.fullmatch(r"[A-Z_][A-Z0-9_]*", value)
    return None if ok else "must be a variable name in capitals, not the key"


def _is_loopback(host: str) -> bool:
    try:
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _base_url(value: Any) -> str | None:
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, TypeError, ValueError):
        return "must be a URL"
    if not url.host:
        return "must be a URL"
    if url.userinfo or "?" in value or "#" in value:
        return "must have no user, password, query or fragment"
    if url.port is not None and not 0 < url.port < 65536:
        return "must have a port from 1 to 65535"  # port 0 would connect to 80
    if url.scheme == "https" or (url.scheme == "http" and _is_loopback(url.host)):
        return None
    return "must be https"


_RUN = {"max_cost_usd": _usd}
_PROVIDER = {"base_url": _base_url, "api_key_env": _env_name}
_MODEL = {
    "provider": _text,
    "model": _text,
    "output_mode": _one_of("json_schema", "json_object", "prompt"),
    "max_tokens_field": _one_of("max_completion_tokens", "max_tokens"),
    "context_tokens": _tokens,
    "max_output_tokens": _tokens,
    "timeout_seconds": _seconds,
    "input_usd_per_mtok": _usd,
    "cached_input_usd_per_mtok": _usd,
    "output_usd_per_mtok": _usd,
}
_ROLES = {"extract": _text, "handbook": _text, "fallback": _text}
_OPTIONAL = {"cached_input_usd_per_mtok", "fallback"}


def _check_table(table: Any, key: str, checks: dict) -> list[str]:
    if not isinstance(table, dict):
        return [f"{key}: must be a table"]
    problems = [f"{key}.{name}: unknown setting" for name in table.keys() - checks]
    for name, check in checks.items():
        if name in table:
            problem = check(table[name])
        else:
            problem = None if name in _OPTIONAL else "missing"
        if problem:
            problems.append(f"{key}.{name}: {problem}")
    return problems


def _check(data: dict) -> list[str]:
    sections = ("run", "providers", "models", "roles")
    problems = [f"{name}: unknown setting" for name in data.keys() - set(sections)]
    problems += _check_table(data.get("run", {}), "run", _RUN)
    for section, checks in (("providers", _PROVIDER), ("models", _MODEL)):
        tables = data.get(section, {})
        if not isinstance(tables, dict) or not tables:
            problems.append(f"{section}: needs at least one table")
            continue
        for name, table in tables.items():
            problems += _check_table(table, f"{section}.{name}", checks)
    problems += _check_table(data.get("roles", {}), "roles", _ROLES)
    return problems + _check_references(data)


def _check_references(data: dict) -> list[str]:
    def table(parent: Any, name: str) -> dict:
        found = parent.get(name)
        return found if isinstance(found, dict) else {}

    models, roles = table(data, "models"), table(data, "roles")
    links = [(f"roles.{role}", alias, models) for role, alias in roles.items()]
    for alias in models:
        provider = table(models, alias).get("provider")
        links.append((f"models.{alias}.provider", provider, table(data, "providers")))
    return [
        f"{key}: no such name"
        for key, name, known in links
        if _text(name) is None and name not in known
    ]


def load_llm_config(path: Path = DEFAULT_LLM_PATH) -> LLMConfig:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
        problems = _check(data)
    except OSError:
        problems = [f"{path}: cannot be read"]
    except (ValueError, ArithmeticError, RecursionError):
        problems = [f"{path}: not valid TOML"]
    if problems:  # raised outside the handler, so no parser error is attached
        raise ConfigError(sorted(problems))

    providers = {name: Provider(name, **t) for name, t in data["providers"].items()}
    models = {}
    for alias, table in data["models"].items():
        input_usd = Decimal(table["input_usd_per_mtok"])
        values = {"cached_input_usd_per_mtok": input_usd, **table}
        values["provider"] = providers[table["provider"]]
        values["timeout_seconds"] = float(table["timeout_seconds"])
        for name, value in table.items():
            if name.endswith("_usd_per_mtok"):
                values[name] = Decimal(value)
        models[alias] = Model(**values)
    return LLMConfig(Decimal(data["run"]["max_cost_usd"]), models, data["roles"])
