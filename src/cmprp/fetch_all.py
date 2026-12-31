"""Weekly fetch: the last good main text of every registered page (F1, F6)."""

import json
import os
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import date
from hashlib import sha256
from pathlib import Path
from typing import Any

import httpx

from .fetch import MIN_TEXT_CHARS, FetchError, PageResult, fetch_page
from .fetch.snapshot import fixture_html
from .fetch.text import CMP_TERM, decode_html, html_to_text, main_text
from .registry import Entry, HostPacer, fetch_source

RETRY_KINDS = {"http_4xx", "http_5xx", "timeout", "connect", "off_site"}
RETRY_DELAY_SECONDS = 300.0
PLACES = (None, "menu", "side", "main")  # of a penalty mention, weakest first


class StoreError(Exception):
    """The store is damaged or cannot be written. Nothing more is fetched."""


@dataclass(frozen=True)
class Record:
    """One source. `last_ok`, `sha256` and `cmp_in` describe the last good text;
    the other results describe the latest run."""

    state: str
    url: str
    final_url: str | None = None
    result: str = ""
    attempts: int = 0
    method: str | None = None
    last_ok: str | None = None
    sha256: str | None = None
    changed: bool = False
    cmp_in: str | None = None  # strongest place that mentions penalties, see PLACES


def _digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def _checksum(rows: list[dict[str, Any]]) -> str:
    return _digest(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode())


class Store:
    """`fetch.json` and `pages/`. Open it before reading the files: that finishes
    or undoes a change that was cut short.

    `fetch.json` is the commit. Until it is saved, a new text waits as `.new` and a
    text to delete as `.old`. Its `sha256` covers `sources`, so an edited field is damage.
    """

    def __init__(self, root: Path) -> None:
        self._index, self._pages = root / "fetch.json", root / "pages"
        self.records: dict[tuple[str, str], Record] = {}
        try:
            self._pages.mkdir(parents=True, exist_ok=True)
            if self._index.exists():
                self._load()
            elif any(self._pages.glob("*/*")):
                raise StoreError("fetch.json is missing but there are saved pages")
            self._recover()
            self._save_index()
        except OSError as exc:
            raise StoreError(f"cannot use the store: {type(exc).__name__}") from exc

    def path(self, state: str, url: str) -> Path:
        return self._pages / state / f"{_digest(url.encode())}.txt"

    def _load(self) -> None:
        try:
            data = json.loads(self._index.read_bytes())
            if _checksum(data["sources"]) != data["sha256"]:
                raise ValueError("sha256")
            for row in data["sources"]:
                record = Record(**row)
                self.records[record.state, record.url] = record
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise StoreError("fetch.json is damaged") from exc

    def _recover(self) -> None:
        """Finish or undo a cut-short change, then check every text and record."""
        dated = {self.path(*key): r for key, r in self.records.items() if r.last_ok}
        for path, record in dated.items():
            new, old = path.with_suffix(".new"), path.with_suffix(".old")
            if new.exists() and _digest(new.read_bytes()) == record.sha256:
                os.replace(new, path)
            elif old.exists() and not path.exists():
                os.replace(old, path)
            if not path.exists() or _digest(path.read_bytes()) != record.sha256:
                raise StoreError(f"saved text does not match fetch.json: {record.url}")
        if set(self._pages.glob("*/*.txt")) - dated.keys():
            raise StoreError("a saved text has no record in fetch.json")
        for pattern in ("*/*.new", "*/*.old"):
            for path in self._pages.glob(pattern):
                path.unlink()

    def _save_index(self) -> None:
        rows = [asdict(self.records[key]) for key in sorted(self.records)]
        new = self._index.with_suffix(".new")
        data = {"sha256": _checksum(rows), "sources": rows}
        new.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
        os.replace(new, self._index)

    def save(self, record: Record, text: str | None) -> None:
        """Save a record, and its text when that changed. The index is the commit."""
        path = self.path(record.state, record.url)
        new = path.with_suffix(".new")
        try:
            if text is not None:
                path.parent.mkdir(exist_ok=True)
                new.write_bytes(text.encode("utf-8"))
            self.records[record.state, record.url] = record
            self._save_index()
            if text is not None:
                os.replace(new, path)
        except OSError as exc:
            raise StoreError(f"cannot write the store: {type(exc).__name__}") from exc

    def prune(self, entries: Iterable[Entry]) -> None:
        """Forget the sources these states no longer list."""
        listed = {entry.state_abb: entry.sources for entry in entries}
        gone = [
            self.records[state, url]
            for state, url in self.records
            if state in listed and url not in listed[state]
        ]
        if not gone:
            return
        paths = [self.path(r.state, r.url) for r in gone if r.last_ok]
        try:
            for path in paths:
                os.replace(path, path.with_suffix(".old"))
            for record in gone:
                del self.records[record.state, record.url]
            self._save_index()
            for path in paths:
                path.with_suffix(".old").unlink()
        except OSError as exc:
            raise StoreError(f"cannot write the store: {type(exc).__name__}") from exc


def page_main_text(page: PageResult) -> tuple[str, str | None]:
    """Text to keep of a fetched page, and where it mentions penalties."""
    mentions = bool(CMP_TERM.search(page.text))
    if page.method == "pdf":
        return page.text, "main" if mentions else None
    body = fixture_html(page.snapshot_path)
    # The snapshot does not keep the charset header: find the one that gave the text.
    charsets = (
        ("utf-8",) if page.method == "browser" else (None, "utf-8", "cp1252", "latin-1")
    )
    for charset in charsets:
        html = decode_html(body, charset)
        if html_to_text(html) == page.text:
            return main_text(html, MIN_TEXT_CHARS)
    return page.text, "menu" if mentions else None


def _is_official(host: str, asked: str, registry_hosts: set[str]) -> bool:
    return host == asked or host.endswith(".gov") or host in registry_hosts


def _attempt(
    entry: Entry,
    old: Record,
    registry_hosts: set[str],
    fetch: Callable[..., PageResult],
    pacer: HostPacer,
) -> tuple[Record, str | None]:
    """Fetch once. Return the new record, and the text when it is good and changed."""
    failed = replace(
        old, attempts=old.attempts + 1, changed=False, final_url=None, method=None
    )
    try:
        page, final_url = fetch_source(entry, old.url, fetch, pacer)
    except FetchError as exc:
        return replace(failed, result=exc.kind), None
    failed = replace(failed, final_url=final_url, method=page.method)
    asked = httpx.URL(old.url).host
    if not _is_official(httpx.URL(final_url).host, asked, registry_hosts):
        return replace(failed, result="off_site"), None
    text, cmp_in = page_main_text(page)
    if len(text) < MIN_TEXT_CHARS:
        return replace(failed, result="empty"), None
    # An error page can still link to the program in its menu or sidebar.
    if PLACES.index(cmp_in) < PLACES.index(old.cmp_in):
        return replace(failed, result="content_lost"), None
    digest = _digest(text.encode("utf-8"))
    changed = digest != old.sha256
    good = replace(
        failed,
        result="ok",
        sha256=digest,
        changed=changed,
        cmp_in=cmp_in,
    )
    return good, text if changed else None


def fetch_all(
    registry: Mapping[str, Entry],
    states: Iterable[str],
    store: Store,
    run_date: date,
    *,
    fetch: Callable[..., PageResult] = fetch_page,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Iterator[Record]:
    """Fetch the states' pages, save each result and yield its record."""
    entries = [registry[state] for state in states]
    hosts = {
        httpx.URL(url).host for entry in registry.values() for url in entry.sources
    }
    pacer = HostPacer(sleep, clock)
    store.prune(entries)

    def save(record: Record, text: str | None) -> Record:
        if record.result == "ok":
            record = replace(record, last_ok=run_date.isoformat())
        store.save(record, text)
        return record

    again: list[tuple[Entry, Record, float]] = []
    for entry in entries:
        for url in entry.sources:
            old = store.records.get(
                (entry.state_abb, url), Record(entry.state_abb, url)
            )
            old = replace(old, attempts=0)
            record, text = _attempt(entry, old, hosts, fetch, pacer)
            if record.result in RETRY_KINDS:
                again.append((entry, record, clock()))
            else:
                yield save(record, text)
    for entry, first, ended in again:
        if (wait := ended + RETRY_DELAY_SECONDS - clock()) > 0:
            sleep(wait)
        yield save(*_attempt(entry, first, hosts, fetch, pacer))


def summarize(
    registry: Mapping[str, Entry], states: Iterable[str], records: Iterable[Record]
) -> dict[str, Any]:
    """Results of one run. `US` is no state, so it has no `fetch_status`."""
    by_source = {(record.state, record.url): record for record in records}
    status: dict[str, list[str]] = {"ok": [], "failed": [], "no_public_page": []}
    for state in states:
        entry = registry[state]
        if entry.has_public_page is False:
            status["no_public_page"].append(state)
        elif entry.program_page_url:
            loaded = {url for url in entry.sources if by_source[state, url].last_ok}
            page = by_source[state, entry.main_page(loaded)]
            status["ok" if page.result == "ok" else "failed"].append(state)
    return {
        "results": dict(Counter(record.result for record in by_source.values())),
        "fetch_status": status,
        "missing": [
            {"state": state, "url": url}
            for (state, url), record in by_source.items()
            if record.last_ok is None
        ],
    }
