"""LLM client: the only way the pipeline calls a provider."""

import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx
from jsonschema import Draft202012Validator

from . import llm_wire
from .config import ConfigError, LLMConfig, Model
from .schema import load_extraction_schema

log = logging.getLogger(__name__)

ROLES = ("extract", "handbook")
ATTEMPTS = 3
# The provider answered, but not usably. Only these lead to the fallback.
UNUSABLE = {
    "refused",
    "truncated",
    "bad_finish",
    "invalid_json",
    "schema_invalid",
    "bad_response",
}
RETRIED = {"connection", "timeout", "server_error", "rate_limited"}
FATAL = {"auth", "quota", "budget_exceeded"}


class LLMError(Exception):
    """Says what failed and where, never what was sent or received."""

    def __init__(
        self, kind: str, role: str, extracted_by: str, status: int | None = None
    ) -> None:
        super().__init__(f"{kind}: role={role} model={extracted_by} status={status}")
        self.kind = kind
        self.role = role
        self.extracted_by = extracted_by
        self.status = status
        self.fatal = kind in FATAL  # the caller must stop the run


class Budget:
    """Spending cap for one process. Share one between all clients and threads."""

    def __init__(self, max_cost_usd: Decimal) -> None:
        self._max = max_cost_usd
        self._spent = Decimal(0)
        self._reserved = Decimal(0)
        self._lock = threading.Lock()

    @property
    def spent(self) -> Decimal:
        with self._lock:
            return self._spent

    def reserve(self, amount: Decimal) -> bool:
        """Hold the amount, or return False if it would pass the cap."""
        with self._lock:
            if self._spent + self._reserved + amount > self._max:
                return False
            self._reserved += amount
            return True

    def settle(self, reserved: Decimal, cost: Decimal) -> None:
        """Replace a reservation with the real cost."""
        with self._lock:
            self._reserved -= reserved
            self._spent += cost


@dataclass(frozen=True)
class LLMResult:
    answer: dict = field(repr=False)
    extracted_by: str
    check_failures: list[str]
    fallback_error: LLMError | None
    cost_usd: Decimal  # this and the token counts cover all attempts
    input_tokens: int  # includes cached_tokens
    cached_tokens: int
    output_tokens: int
    prompt_sha256: str


@dataclass
class _Tally:
    cost: Decimal = Decimal(0)
    input: int = 0
    cached: int = 0
    output: int = 0


class LLMClient:
    """Sends one page to the model of a role, and to the fallback if needed."""

    def __init__(
        self,
        config: LLMConfig,
        budget: Budget,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._config = config
        self._budget = budget
        self._sleep = sleep
        schema = load_extraction_schema()
        self._validator = Draft202012Validator(schema)
        self._schema = llm_wire.sent_schema(schema)
        used = [config.models[alias].provider for alias in config.roles.values()]
        keys = {p.name: os.environ.get(p.api_key_env, "") for p in used}
        # A key with other characters fails later, in an error that quotes it.
        bad = {
            f"{p.api_key_env}: unset, empty or not plain ASCII"
            for p in used
            if not re.fullmatch("[!-~]+", keys[p.name])
        }
        if bad:
            raise ConfigError(sorted(bad))
        # httpx.Headers hides the key in its repr.
        self._headers = {
            name: httpx.Headers(
                {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
            )
            for name, key in keys.items()
        }

    def extract(
        self,
        role: str,
        prompt: str,
        page_text: str,
        check: Callable[[dict], list[str]],
    ) -> LLMResult:
        """Return an answer valid against the full schema, or raise LLMError."""
        if role not in ROLES:
            raise ValueError("role must be extract or handbook")
        models = [self._config.models[self._config.roles[role]]]
        if "fallback" in self._config.roles:
            fallback = self._config.models[self._config.roles["fallback"]]
            if fallback.extracted_by != models[0].extracted_by:
                models.append(fallback)

        tally, error, valid = _Tally(), None, []
        with httpx.Client(follow_redirects=False, trust_env=False) as http:
            for model in models:
                request = llm_wire.build_request(model, prompt, page_text, self._schema)
                try:
                    answer = self._ask(http, role, model, request, tally)
                except LLMError as exc:
                    if model is models[0] and exc.kind not in UNUSABLE:
                        raise
                    error = exc.with_traceback(None)
                    continue
                failures = list(check(answer))
                valid.append((model, answer, failures, llm_wire.prompt_sha256(request)))
                if not failures:
                    break
                log.warning(
                    "role=%s model=%s check=%s", role, model.extracted_by, failures
                )
        if not valid:
            raise error from None

        # Reversed, so a tie goes to the fallback.
        model, answer, failures, sha = min(reversed(valid), key=lambda v: len(v[2]))
        fallback_error = None
        if failures and len(valid) == 1 and model is models[0]:
            fallback_error = error or LLMError(
                "fallback_missing", role, model.extracted_by
            )
        return LLMResult(
            answer,
            model.extracted_by,
            failures,
            fallback_error,
            tally.cost,
            tally.input,
            tally.cached,
            tally.output,
            sha,
        )

    def _ask(
        self, http: httpx.Client, role: str, model: Model, request: dict, tally: _Tally
    ) -> dict:
        """Get one schema-valid answer from one model."""
        body, status = self._call(http, role, model, request, tally)
        kind, answer = llm_wire.read_answer(body)
        where = ""
        if kind is None:
            errors = self._validator.iter_errors(answer)
            broken = min(errors, key=lambda e: e.json_path, default=None)
            if broken is None:
                return answer
            kind = "schema_invalid"
            where = f" path={broken.json_path} keyword={broken.validator}"
        log.warning("%s: role=%s model=%s%s", kind, role, model.extracted_by, where)
        raise LLMError(kind, role, model.extracted_by, status) from None

    def _call(
        self, http: httpx.Client, role: str, model: Model, request: dict, tally: _Tally
    ) -> tuple[Any, int | None]:
        """Send one request, with retries. Every attempt is reserved and settled."""

        def failed(kind: str, status: int | None = None) -> LLMError:
            log.warning(
                "%s: role=%s model=%s status=%s", kind, role, model.extracted_by, status
            )
            return LLMError(kind, role, model.extracted_by, status)

        # A lone surrogate becomes its own JSON escape, so the page is unchanged.
        content = json.dumps(request, ensure_ascii=False).encode(
            "utf-8", "backslashreplace"
        )
        estimate = len(content)  # bytes, which overstates tokens
        if estimate + model.max_output_tokens > model.context_tokens:
            raise failed("page_too_long")
        input_rate = max(model.input_usd_per_mtok, model.cached_input_usd_per_mtok)
        reserved = (
            estimate * input_rate + model.max_output_tokens * model.output_usd_per_mtok
        ) / 1_000_000
        headers = self._headers[model.provider.name]
        for attempt in range(1, ATTEMPTS + 1):
            if not self._budget.reserve(reserved):
                raise failed("budget_exceeded")
            cost = reserved  # stands if anything below raises
            try:
                reply = llm_wire.send(http, model, headers, content)
                usage = llm_wire.read_usage(reply.body) if reply.kind is None else None
                if usage:
                    cost = llm_wire.cost(model, *usage)
                elif reply.free:
                    cost = Decimal(0)
            finally:
                self._budget.settle(reserved, cost)
            prompt, cached, output = usage or (0, 0, 0)
            if cost > reserved:
                log.warning(
                    "usage above the reservation: role=%s model=%s "
                    "input=%d cached=%d output=%d",
                    role,
                    model.extracted_by,
                    prompt,
                    cached,
                    output,
                )
            tally.cost += cost
            tally.input += prompt
            tally.cached += cached
            tally.output += output
            log.info(
                "role=%s model=%s attempt=%d kind=%s status=%s "
                "input=%d cached=%d output=%d cost_usd=%s",
                role,
                model.extracted_by,
                attempt,
                reply.kind or "answered",
                reply.status,
                prompt,
                cached,
                output,
                cost,
            )
            if reply.kind is None:
                return reply.body, reply.status
            wait = llm_wire.retry_wait(reply.headers, attempt)
            if reply.kind not in RETRIED or attempt == ATTEMPTS or wait is None:
                raise failed(reply.kind, reply.status)
            self._sleep(wait)
        raise AssertionError("unreachable")
