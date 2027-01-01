"""Registry: the official pages to fetch for each state, DC and CMS (`US`)."""

import time
import tomllib
from collections.abc import Callable, Container, Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import httpx

from .config import ConfigError
from .fetch import FetchError, PageResult, fetch_page
from .fetch.text import CMP_TERM

DEFAULT_REGISTRY_PATH = Path(__file__).resolve().parents[2] / "config" / "sources.toml"
HOST_DELAY_SECONDS = 1.0
NO_HTTPS = "no working https"  # the note must say this to allow an http URL

# fmt: off
STATE_NAMES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii",
    "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island",
    "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas",
    "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}
# fmt: on


@dataclass(frozen=True)
class Entry:
    """One table of the file. The three state fields are None for `US`."""

    state_abb: str
    sources: tuple[str, ...]
    checked: date
    note: str = ""
    state_name: str | None = None
    has_public_page: bool | None = None
    program_page_url: str | None = None
    browser: bool = False  # always render its pages
    stand_in: str | None = None  # read while the program page has never loaded

    def main_page(self, loaded: Container[str]) -> str | None:
        """The page the state depends on, given the sources that ever loaded."""
        if self.stand_in and self.program_page_url not in loaded:
            return self.stand_in
        return self.program_page_url


_TYPES = {
    "sources": (list, "a list"),
    "checked": (date, "a date"),
    "note": (str, "text"),
    "state_name": (str, "text"),
    "has_public_page": (bool, "true or false"),
    "program_page_url": (str, "text"),
    "browser": (bool, "true or false"),
    "stand_in": (str, "text"),
}
_US_KEYS = ("sources", "checked", "note")
_OPTIONAL = {"note", "program_page_url", "browser", "stand_in"}


def _url_problem(value: Any, note: str) -> str | None:
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, TypeError, ValueError):
        return "must be a URL"
    if not url.host or value != value.strip():
        return "must be a URL"
    if "@" in url.netloc.decode() or url.userinfo:
        return "must have no user or password"
    if url.scheme == "https" or (url.scheme == "http" and NO_HTTPS in note):
        return None
    return f"must be https, or http with a note saying '{NO_HTTPS}'"


def _same_page_key(url: str) -> str:
    return str(httpx.URL(url).copy_with(fragment=None))


def _check_shape(key: str, table: Any) -> list[str]:
    if not isinstance(table, dict):
        return [f"{key}: must be a table"]
    allowed = _US_KEYS if key == "US" else tuple(_TYPES)
    problems = [f"{key}.{name}: unknown key" for name in table if name not in allowed]
    for name in allowed:
        kind, label = _TYPES[name]
        if name not in table:
            if name not in _OPTIONAL:
                problems.append(f"{key}.{name}: missing")
        elif type(table[name]) is not kind:  # exact: a datetime is not a date
            problems.append(f"{key}.{name}: must be {label}")
    return problems


def _check_table(key: str, table: Any) -> list[str]:
    problems = _check_shape(key, table)
    if problems:
        return problems
    note, sources = table.get("note", ""), table["sources"]
    if "\n" in note:
        problems.append(f"{key}.note: must be one line")
    for index, url in enumerate(sources):
        if problem := _url_problem(url, note):
            problems.append(f"{key}.sources[{index}]: {problem}")
    if not problems and len({_same_page_key(url) for url in sources}) < len(sources):
        problems.append(f"{key}.sources: repeated URL")
    if key == "US":
        return problems if sources else [f"{key}.sources: must not be empty"]
    return problems + _check_state(key, table)


def _check_state(key: str, table: dict) -> list[str]:
    problems = []
    page, sources = table.get("program_page_url"), table["sources"]
    if table["state_name"] != STATE_NAMES[key]:
        problems.append(f"{key}.state_name: must be {STATE_NAMES[key]}")
    if not table["has_public_page"]:
        if page is not None:
            problems.append(f"{key}.program_page_url: not allowed without a page")
        if sources:
            problems.append(f"{key}.sources: must be empty without a page")
        if not table.get("note", "").strip():
            problems.append(f"{key}.note: must name the sites searched")
    elif page is None:
        problems.append(f"{key}.program_page_url: missing")
    else:
        if problem := _url_problem(page, table.get("note", "")):
            problems.append(f"{key}.program_page_url: {problem}")
        if not sources or sources[0] != page:
            problems.append(f"{key}.sources: must start with program_page_url")
    stand_in = table.get("stand_in")
    if stand_in is not None and stand_in not in sources[1:]:
        problems.append(f"{key}.stand_in: must be one of the other sources")
    return problems


def _check(data: dict) -> list[str]:
    expected = {*STATE_NAMES, "US"}
    problems = [f"{key}: missing table" for key in expected - data.keys()]
    problems += [f"{key}: unknown table" for key in data.keys() - expected]
    for key in expected & data.keys():
        problems += _check_table(key, data[key])
    return problems


def load_registry(path: Path = DEFAULT_REGISTRY_PATH) -> dict[str, Entry]:
    """Return one entry per table, in file order. Raise ConfigError on any problem."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        problems = _check(data)
    except OSError:
        problems = [f"{path}: cannot be read"]
    except (ValueError, RecursionError):
        problems = [f"{path}: not valid TOML"]
    if problems:
        raise ConfigError(sorted(problems))
    return {
        key: Entry(state_abb=key, **{**table, "sources": tuple(table["sources"])})
        for key, table in data.items()
    }


def public_final_url(url: str, final_url: str) -> str:
    """The final URL without a query we did not ask for: it can hold our IP or a token."""
    final = httpx.URL(final_url)
    if final.query != httpx.URL(url).query:
        final = final.copy_with(query=None)
    return str(final)


class HostPacer:
    """Keeps a delay between requests to one host."""

    def __init__(
        self, sleep: Callable[[float], None], clock: Callable[[], float]
    ) -> None:
        self._sleep, self._clock = sleep, clock
        self._finished: dict[str, float] = {}  # host to the end of its last request

    def wait(self, host: str) -> None:
        if host in self._finished:
            wait = self._finished[host] + HOST_DELAY_SECONDS - self._clock()
            if wait > 0:
                self._sleep(wait)

    def done(self, *hosts: str) -> None:
        self._finished |= dict.fromkeys(hosts, self._clock())


def fetch_source(
    entry: Entry, url: str, fetch: Callable[..., PageResult], pacer: HostPacer
) -> tuple[PageResult, str]:
    """Fetch one page politely. Return it with a final URL that is safe to publish."""
    host = httpx.URL(url).host
    hosts = {host}
    pacer.wait(host)
    try:
        page = fetch(url, always_render=True) if entry.browser else fetch(url)
        hosts.add(httpx.URL(page.final_url).host)
    finally:
        pacer.done(*hosts)
    return page, public_final_url(url, page.final_url)


def check_sources(
    entries: Iterable[Entry],
    *,
    fetch: Callable[..., PageResult] = fetch_page,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Iterator[dict[str, Any]]:
    """Fetch every URL and yield one result each. Never includes page text."""
    pacer = HostPacer(sleep, clock)
    for entry in entries:
        for url in entry.sources:
            row = {"state": entry.state_abb, "url": url, "final_url": None}
            row |= {"result": "ok", "method": None, "chars": 0, "mentions_cmp": False}
            try:
                page, row["final_url"] = fetch_source(entry, url, fetch, pacer)
            except FetchError as exc:
                row["result"] = exc.kind
            else:
                row["method"], row["chars"] = page.method, len(page.text)
                row["mentions_cmp"] = bool(CMP_TERM.search(page.text))
            yield row
