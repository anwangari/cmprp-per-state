"""Extract stage: each state's saved pages, one model call, one checked JSON file."""

import json
import os
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import Any

from .build import load_state_file
from .config import LLMConfig
from .evidence import Checked, Page, check_answer
from .fetch_all import Store
from .llm import Budget, LLMClient, LLMError
from .registry import Entry
from .schema import load_extraction_schema

PROMPT_PATH = Path(__file__).resolve().parents[2] / "prompts" / "extract.md"
# Raise this when a change in evidence.py or people.py must reach unchanged states,
# such as a stricter check for names: every state is then sent again.
CHECKS_VERSION = 1


@dataclass(frozen=True)
class Outcome:
    """What happened to one state. Never includes page text or quotes."""

    state: str
    result: str  # extracted, unchanged, kept, failed or no_public_page
    reason: str | None = None  # why it was kept or failed
    sent: bool = False
    extracted_by: str | None = None
    fallback_error: str | None = None
    drops: dict[str, int] = field(default_factory=dict)
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0


# The model call


def setting_sha256(config: LLMConfig, prompt: str) -> str:
    """Fingerprint of everything but the pages that shapes an answer."""
    roles = [config.roles[r] for r in ("extract", "fallback") if r in config.roles]
    models = [config.models[alias] for alias in roles]
    used = [[m.extracted_by, m.output_mode, m.max_output_tokens] for m in models]
    shaped_by = [prompt, load_extraction_schema(), used, CHECKS_VERSION]
    parts = json.dumps(shaped_by, sort_keys=True)
    return sha256(parts.encode()).hexdigest()


def join_pages(pages: Sequence[Page]) -> str:
    """All pages in one text. A page cannot contain the hash of its own text, so it
    cannot fake a marker."""
    code = sha256("\n".join(page.text for page in pages).encode()).hexdigest()[:12]
    return "\n\n".join(
        f"=== {code} PAGE {number} OF {len(pages)}: {page.url} ===\n{page.text}"
        for number, page in enumerate(pages, 1)
    )


def _ask(
    client: LLMClient, prompt: str, pages: Sequence[Page]
) -> tuple[Checked, dict[str, Any]]:
    """The checked answer, and the numbers to report. Raises LLMError."""
    result = client.extract(
        "extract",
        prompt,
        join_pages(pages),
        lambda answer: check_answer(answer, pages).drops,
    )
    error = result.fallback_error
    if error and error.fatal:
        raise error
    checked = check_answer(result.answer, pages)
    return checked, {
        "sent": True,
        "extracted_by": result.extracted_by,
        "fallback_error": error.kind if error else None,
        "drops": dict(Counter(checked.drops)),
        "input_tokens": result.input_tokens,
        "cached_tokens": result.cached_tokens,
        "output_tokens": result.output_tokens,
    }


def _was_sent(error: LLMError, budget: Budget, spent_before: Decimal) -> bool:
    """True when a request of this state reached the provider."""
    return error.status is not None or budget.spent > spent_before


# State files


def _write(path: Path, data: dict, is_state_file: bool = True) -> None:
    """Replace a file in one step, after the build's own check of a state file."""
    new = path.with_suffix(".new")
    try:
        text = json.dumps(data, indent=1, ensure_ascii=False) + "\n"
        new.write_text(text, encoding="utf-8")
        if is_state_file:
            load_state_file(new)
        os.replace(new, path)
    finally:
        new.unlink(missing_ok=True)


def _registry_fields(entry: Entry) -> dict[str, Any]:
    names = ("state_abb", "state_name", "has_public_page", "program_page_url")
    return {name: getattr(entry, name) for name in names}


def _without_pages(entry: Entry, status: str) -> dict[str, Any]:
    empty = {"last_checked": None, "contact_verified": None, "pages": []}
    return _registry_fields(entry) | {"fetch_status": status} | empty


def _page_entry(url: str, checked: Checked, extracted_by: str) -> dict[str, Any]:
    found = {
        key: [True] * len(checked.extraction[key])
        for key in ("requirements", "evidence")
    }
    return {
        "source_url": url,
        "source_urls": checked.source_urls,
        "extracted_by": extracted_by,
        "extraction": checked.extraction,
        "quote_verified": found,
    }


def _contact_day(page: dict, state: str, store: Store) -> str | None:
    """The day the contact page was last fetched well: every value is in that text."""
    url = page["source_urls"].get("state")
    return store.records[(state, url)].last_ok if url else None


def _lost(good: dict | None, answer: dict) -> str | None:
    """What the last good file has and the new answer has none of."""
    for key, reason in (("opportunities", "no_grant"), ("requirements", "no_rule")):
        had = good and any(page["extraction"][key] for page in good["pages"])
        if had and not answer[key]:
            return reason
    return None


def _good_pages(entry: Entry, store: Store) -> tuple[list[Page], dict[str, str]]:
    """The last good text of each source, in registry order, and its hashes."""
    pages, hashes = [], {}
    for url in entry.sources:
        record = store.records.get((entry.state_abb, url))
        if record and record.last_ok:
            data = store.path(entry.state_abb, url).read_bytes()
            pages.append(Page(url, data.decode("utf-8")))
            hashes[url] = record.sha256
    return pages, hashes


# The run


def _extract_state(
    entry: Entry,
    last: dict | None,
    store: Store,
    run_date: date,
    client: LLMClient,
    budget: Budget,
    prompt: str,
    setting: str,
) -> tuple[dict, Outcome]:
    """The state's new file and what happened. A fatal LLMError is raised."""
    state, today = entry.state_abb, run_date.isoformat()
    if not entry.has_public_page:
        return _without_pages(entry, "no_public_page"), Outcome(state, "no_public_page")
    good = last if last and last["pages"] else None

    def keep(reason: str, **report: Any) -> tuple[dict, Outcome]:
        if good is None:
            record = _without_pages(entry, "failed")
            return record, Outcome(state, "failed", reason, **report)
        record = good | _registry_fields(entry) | {"fetch_status": "failed"}
        return record, Outcome(state, "kept", reason, **report)

    pages, hashes = _good_pages(entry, store)
    main_url = entry.main_page(hashes)
    main = store.records.get((state, main_url))
    if main is None or main.result == "ok" and main.last_ok != today:
        return keep("not_fetched")  # e.g. the fetch was cut short
    if main.result != "ok":
        return keep(f"fetch:{main.result}")

    pages.sort(key=lambda page: page.url != main_url)  # the main page goes first
    source = {"pages": hashes, "setting": setting}
    checked_today = {"fetch_status": "ok", "last_checked": today}
    if good and good.get("extracted_from") == source:
        record = good | _registry_fields(entry) | checked_today
        record["contact_verified"] = _contact_day(good["pages"][0], state, store)
        return record, Outcome(state, "unchanged")
    spent = budget.spent
    try:
        checked, report = _ask(client, prompt, pages)
    except LLMError as exc:
        if exc.fatal:
            raise
        return keep(f"model:{exc.kind}", sent=_was_sent(exc, budget, spent))
    if checked.all_rejected:
        return keep("all_grants_rejected", **report)
    if reason := _lost(good, checked.extraction):
        return keep(reason, **report)
    page = _page_entry(main_url, checked, report["extracted_by"])
    record = _registry_fields(entry) | checked_today
    record |= {"pages": [page], "extracted_from": source}
    record["contact_verified"] = _contact_day(page, state, store)
    return record, Outcome(state, "extracted", **report)


def extract_all(
    registry: Mapping[str, Entry],
    states: Iterable[str],
    store: Store,
    output: Path,
    run_date: date,
    client: LLMClient,
    budget: Budget,
    prompt: str,
    setting: str,
) -> Iterator[Outcome]:
    """Write each state's file and yield what happened. A damaged file stops the run
    before anything is sent. A fatal LLMError is raised after the state's outcome,
    and its file stays as it is."""
    states = list(states)
    paths = {state: output / f"{state}.json" for state in states}
    last = {s: load_state_file(p) for s, p in paths.items() if p.exists()}
    output.mkdir(parents=True, exist_ok=True)
    for state in states:
        entry, old, spent = registry[state], last.get(state), budget.spent
        try:
            record, outcome = _extract_state(
                entry, old, store, run_date, client, budget, prompt, setting
            )
        except LLMError as exc:
            if _was_sent(exc, budget, spent):
                yield Outcome(state, "failed", f"model:{exc.kind}", sent=True)
            raise
        _write(paths[state], record)
        yield outcome


def _saved_pages(folder: Path) -> list[Page]:
    """The pages of a saved test state, in the order its README gives."""
    return [
        Page(
            json.loads((source / "meta.json").read_text(encoding="utf-8"))["url"],
            (source / "text.txt").read_bytes().decode("utf-8"),
        )
        for source in (folder, *sorted((folder / "sources").glob("*/")))
    ]


def predict_all(
    fixtures: Path,
    states: Iterable[str],
    output: Path,
    client: LLMClient,
    budget: Budget,
    prompt: str,
) -> Iterator[Outcome]:
    """Write the checked answer for each saved test state, for `cmprp eval`."""
    states = list(states)
    output.mkdir(parents=True, exist_ok=True)
    for state in states:  # an old answer must not be scored as a new one
        (output / f"{state}.json").unlink(missing_ok=True)
    for state in states:
        spent = budget.spent
        try:
            checked, report = _ask(client, prompt, _saved_pages(fixtures / state))
        except LLMError as exc:
            sent = _was_sent(exc, budget, spent)
            if sent or not exc.fatal:
                yield Outcome(state, "failed", f"model:{exc.kind}", sent=sent)
            if exc.fatal:
                raise
            continue
        _write(output / f"{state}.json", checked.extraction, is_state_file=False)
        yield Outcome(state, "extracted", **report)


def summarize(
    states: Iterable[str], outcomes: Sequence[Outcome], spent: Decimal
) -> dict[str, Any]:
    """Results of one run. The cost covers every call, the tokens only usable answers."""

    def names(result: str) -> list[str]:
        return [o.state for o in outcomes if o.result == result]

    def reasons(result: str) -> dict[str, str | None]:
        return {o.state: o.reason for o in outcomes if o.result == result}

    drops: Counter[str] = Counter()
    for outcome in outcomes:
        drops.update(outcome.drops)
    reached = {outcome.state for outcome in outcomes}
    tokens = ("input_tokens", "cached_tokens", "output_tokens")
    return {
        "sent": [o.state for o in outcomes if o.sent],
        "extracted": names("extracted"),
        "unchanged": names("unchanged"),
        "kept": reasons("kept"),
        "failed": reasons("failed"),
        "no_public_page": names("no_public_page"),
        "not_reached": [state for state in states if state not in reached],
        "drops": dict(drops),
        **{name: sum(asdict(o)[name] for o in outcomes) for name in tokens},
        "cost_usd": str(spent),
    }
