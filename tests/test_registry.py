import json
import re
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import FixtureServer, Route

from cmprp import cli, registry
from cmprp.config import ConfigError
from cmprp.fetch import FetchError, PageResult, fetch_page
from cmprp.registry import STATE_NAMES, Entry, check_sources, load_registry

PAGE = "https://ky.example.gov/cmp"
DATE = "2026-12-31"


def table(**changes: str | None) -> dict[str, str]:
    """Keys to raw TOML values for a valid state; None drops the key."""
    values = {
        "has_public_page": "true",
        "program_page_url": f'"{PAGE}"',
        "sources": f'["{PAGE}"]',
        "checked": DATE,
        **changes,
    }
    return {key: value for key, value in values.items() if value is not None}


def write(tmp_path: Path, tables: dict[str, dict[str, str]] | None = None) -> Path:
    """A valid 52-table file, with `tables` replacing or adding some."""
    data = {
        key: {"state_name": f'"{name}"', **table()} for key, name in STATE_NAMES.items()
    }
    data["US"] = {"sources": '["https://www.cms.gov/a.pdf"]', "checked": DATE}
    data |= tables or {}
    path = tmp_path / "sources.toml"
    path.write_text(
        "\n".join(
            f"[{key}]\n" + "".join(f"{k} = {v}\n" for k, v in values.items())
            for key, values in data.items()
        ),
        encoding="utf-8",
    )
    return path


def ky(**changes: str | None) -> dict[str, dict[str, str]]:
    return {"KY": {"state_name": '"Kentucky"', **table(**changes)}}


def problems(path: Path) -> list[str]:
    with pytest.raises(ConfigError) as caught:
        load_registry(path)
    return caught.value.problems


def test_loads_typed_entries(tmp_path: Path) -> None:
    entries = load_registry(write(tmp_path))
    assert len(entries) == 52
    assert entries["KY"] == Entry(
        "KY", (PAGE,), date(2026, 12, 31), "", "Kentucky", True, PAGE
    )
    assert entries["US"].state_name is None


def test_state_without_page(tmp_path: Path) -> None:
    changes = ky(
        has_public_page="false",
        program_page_url=None,
        sources="[]",
        note='"Searched a.gov"',
    )
    entry = load_registry(write(tmp_path, changes))["KY"]
    assert (entry.has_public_page, entry.sources) == (False, ())


NOT_HTTPS = (
    "KY.sources[1]: must be https, or http with a note saying 'no working https'"
)
NO_PAGE: dict[str, str | None] = {
    "has_public_page": "false",
    "program_page_url": None,
    "sources": "[]",
    "note": '"Searched a.gov"',
}


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"colour": '"red"'}, "KY.colour: unknown key"),
        ({"checked": None}, "KY.checked: missing"),
        ({"checked": '"2026-12-31"'}, "KY.checked: must be a date"),
        ({"checked": "2026-12-31T00:00:00"}, "KY.checked: must be a date"),
        ({"has_public_page": "1"}, "KY.has_public_page: must be true or false"),
        ({"sources": f'"{PAGE}"'}, "KY.sources: must be a list"),
        ({"sources": f'["{PAGE}", 3]'}, "KY.sources[1]: must be a URL"),
        ({"browser": '"yes"'}, "KY.browser: must be true or false"),
        ({"stand_in": "1"}, "KY.stand_in: must be text"),
        ({"stand_in": f'"{PAGE}"'}, "KY.stand_in: must be one of the other sources"),
        (
            {"stand_in": '"https://ky.gov/x"'},
            "KY.stand_in: must be one of the other sources",
        ),
        (
            {**NO_PAGE, "stand_in": '"https://ky.gov/x"'},
            "KY.stand_in: must be one of the other sources",
        ),
        ({"note": '"a\\nb"'}, "KY.note: must be one line"),
        ({"state_name": '"Ohio"'}, "KY.state_name: must be Kentucky"),
        (
            {"sources": f'["{PAGE}", "http://ky.gov/a"]'},
            NOT_HTTPS,
        ),
        (
            {"sources": f'["{PAGE}", "ftp://ky.gov/a"]', "note": '"no working https"'},
            NOT_HTTPS,
        ),
        (
            {"sources": f'["{PAGE}", "https://me:pw@ky.gov/a"]'},
            "KY.sources[1]: must have no user or password",
        ),
        ({"sources": f'["{PAGE}", "{PAGE}"]'}, "KY.sources: repeated URL"),
        ({"sources": f'["{PAGE}", "{PAGE}#x"]'}, "KY.sources: repeated URL"),
        (
            {"sources": f'["https://ky.gov/b", "{PAGE}"]'},
            "KY.sources: must start with program_page_url",
        ),
        ({"sources": "[]"}, "KY.sources: must start with program_page_url"),
        ({"program_page_url": None}, "KY.program_page_url: missing"),
        (
            {**NO_PAGE, "program_page_url": f'"{PAGE}"'},
            "KY.program_page_url: not allowed without a page",
        ),
        (
            {**NO_PAGE, "sources": f'["{PAGE}"]'},
            "KY.sources: must be empty without a page",
        ),
        ({**NO_PAGE, "note": '" "'}, "KY.note: must name the sites searched"),
        ({**NO_PAGE, "note": None}, "KY.note: must name the sites searched"),
    ],
)
def test_rejects_bad_state(
    tmp_path: Path, changes: dict[str, str | None], problem: str
) -> None:
    assert problems(write(tmp_path, ky(**changes))) == [problem]


def test_browser_is_off_unless_set(tmp_path: Path) -> None:
    entries = load_registry(write(tmp_path, ky(browser="true")))
    assert [key for key, entry in entries.items() if entry.browser] == ["KY"]


def test_real_file_has_two_stand_ins() -> None:
    named = {key: entry for key, entry in load_registry().items() if entry.stand_in}
    assert set(named) == {"IA", "OH"}
    for entry in named.values():
        assert entry.main_page(()) == entry.stand_in == entry.sources[1]
        assert entry.main_page(entry.sources) == entry.program_page_url


def test_real_file_renders_only_arizona() -> None:
    assert [key for key, entry in load_registry().items() if entry.browser] == ["AZ"]


def test_http_allowed_when_note_says_so(tmp_path: Path) -> None:
    changes = ky(
        sources=f'["{PAGE}", "http://ky.gov/a"]', note='"ky.gov has no working https"'
    )
    assert load_registry(write(tmp_path, changes))["KY"].sources[1] == "http://ky.gov/a"


def test_rejects_wrong_set_of_tables(tmp_path: Path) -> None:
    path = write(tmp_path, {"PR": {"state_name": '"Puerto Rico"', **table()}})
    text = path.read_text(encoding="utf-8").replace("[KY]", "[XX]")
    path.write_text(text, encoding="utf-8")
    assert problems(path) == [
        "KY: missing table",
        "PR: unknown table",
        "XX: unknown table",
    ]


@pytest.mark.parametrize(
    ("us", "problem"),
    [
        ({"sources": "[]", "checked": DATE}, "US.sources: must not be empty"),
        (
            {"sources": '["https://a.gov"]', "checked": DATE, "state_name": '"US"'},
            "US.state_name: unknown key",
        ),
        (
            {"sources": '["https://a.gov"]', "checked": DATE, "browser": "true"},
            "US.browser: unknown key",
        ),
    ],
)
def test_rejects_bad_us(tmp_path: Path, us: dict[str, str], problem: str) -> None:
    assert problems(write(tmp_path, {"US": us})) == [problem]


def test_rejects_table_that_is_a_value(tmp_path: Path) -> None:
    path = write(tmp_path)
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"\[KY\]\n.*?\n\n", "", text, flags=re.DOTALL)
    path.write_text("KY = 1\n" + text, encoding="utf-8")
    assert problems(path) == ["KY: must be a table"]


def test_rejects_missing_and_broken_file(tmp_path: Path) -> None:
    path = tmp_path / "x.toml"
    assert problems(path) == [f"{path}: cannot be read"]
    path.write_text("[KY", encoding="utf-8")
    assert problems(path) == [f"{path}: not valid TOML"]


def test_real_file() -> None:
    entries = load_registry()
    assert set(entries) == {*STATE_NAMES, "US"}
    text = registry.DEFAULT_REGISTRY_PATH.read_text(encoding="utf-8")
    assert "@" not in text
    assert not re.search(r"\(?\b\d{3}\)?[-. ]\d{3}[-. ]\d{4}\b", text)


# Official state hosts outside .gov.
OTHER_OFFICIAL_HOSTS = {"ahca.myflorida.com", "ohflac.wvdhhr.org"}


def test_real_file_uses_official_hosts() -> None:
    urls = [url for entry in load_registry().values() for url in entry.sources]
    hosts = {httpx.URL(url).host for url in urls}
    assert {h for h in hosts if not h.endswith(".gov")} == OTHER_OFFICIAL_HOSTS


# check-sources


def page(url: str, text: str = "x", final_url: str | None = None) -> PageResult:
    return PageResult(
        url, final_url or url, "text/html", "http", text, "", "", Path(), []
    )


def entry(state: str, *urls: str) -> Entry:
    return Entry(state, urls, date(2026, 12, 31))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Civil Money Penalty funds", True),
        ("civil\nmonetary  penalties", True),
        ("civil penalties", False),
    ],
)
def test_mentions_cmp(text: str, expected: bool) -> None:
    url = "https://a.gov/1"
    rows = list(check_sources([entry("KY", url)], fetch=lambda u: page(u, text)))
    assert rows == [
        {
            "state": "KY",
            "url": url,
            "final_url": url,
            "result": "ok",
            "method": "http",
            "chars": len(text),
            "mentions_cmp": expected,
        }
    ]


@pytest.mark.parametrize(
    ("asked", "final", "shown"),
    [
        ("https://a.gov/1", "https://a.gov/2?token=3", "https://a.gov/2"),
        ("https://a.gov/1?id=3", "https://a.gov/2?id=3", "https://a.gov/2?id=3"),
        ("https://a.gov/1?id=3", "https://a.gov/1?id=3&s=4", "https://a.gov/1"),
        (
            "https://a.gov/1",
            "https://wall.example/?ip=192.0.2.1",
            "https://wall.example/",
        ),
    ],
)
def test_final_url_keeps_only_the_query_we_asked_for(
    asked: str, final: str, shown: str
) -> None:
    rows = check_sources([entry("KY", asked)], fetch=lambda u: page(u, final_url=final))
    assert [row["final_url"] for row in rows] == [shown]


def test_browser_state_is_rendered() -> None:
    asked: list[bool] = []

    def fetch(url: str, *, always_render: bool = False) -> PageResult:
        asked.append(always_render)
        return page(url)

    az = Entry("AZ", ("https://a.gov",), date(2026, 12, 31), browser=True)
    list(check_sources([az, entry("KY", "https://b.gov")], fetch=fetch))
    assert asked == [True, False]


def test_waits_between_requests_to_one_host() -> None:
    now = 100.0
    starts: list[tuple[str, float]] = []

    def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    def fetch(url: str) -> PageResult:
        nonlocal now
        starts.append((url, now))
        now += 0.25
        if url.endswith("/bad"):
            raise FetchError("timeout", url)
        final = "https://c.gov/moved" if url.endswith("/old") else url
        return page(url, final_url=final)

    entries = [
        entry("KY", "https://a.gov/bad", "https://a.gov/2", "https://b.gov/old"),
        entry("OH", "https://c.gov/1", "https://A.gov/3"),
    ]
    list(check_sources(entries, fetch=fetch, sleep=sleep, clock=lambda: now))
    assert starts == [
        ("https://a.gov/bad", 100.0),
        ("https://a.gov/2", 101.25),
        ("https://b.gov/old", 101.5),
        ("https://c.gov/1", 102.75),  # b.gov redirected to c.gov
        ("https://A.gov/3", 103.0),
    ]


def test_goes_on_after_a_malformed_redirect(
    server: FixtureServer, tmp_path: Path
) -> None:
    server.routes["/old"] = Route(status=302, headers={"Location": "https://[broken"})
    server.file("/ok", "basic.html", "text/html")
    rows = check_sources(
        [entry("KY", server.url("/old"), server.url("/ok"))],
        fetch=lambda url: fetch_page(url, snapshot_dir=tmp_path),
        sleep=lambda seconds: None,
    )
    assert [row["result"] for row in rows] == ["bad_redirect", "ok"]


Run = Callable[..., tuple[int, list[dict[str, Any]], str]]


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Run:
    """Run the command on two fake states; URLs ending in /bad fail."""

    def fetch(url: str) -> PageResult:
        if url.endswith("/bad"):
            raise FetchError("http_404", url)
        return page(url, "SECRET civil money penalty")

    entries = {
        "KY": entry("KY", "https://a.gov/bad", "https://b.gov/ok"),
        "OH": entry("OH", "https://c.gov/ok"),
    }
    monkeypatch.setattr(registry, "load_registry", lambda: entries)
    monkeypatch.setitem(check_sources.__kwdefaults__, "fetch", fetch)

    def call(*args: str) -> tuple[int, list[dict[str, Any]], str]:
        code = cli.main(["check-sources", *args])
        out = capsys.readouterr()
        assert "SECRET" not in out.out + out.err
        return code, [json.loads(line) for line in out.out.splitlines()], out.err

    return call


def test_command_goes_on_after_a_failure(run: Run) -> None:
    code, rows, err = run()
    assert code == 1
    assert [(row["state"], row["result"]) for row in rows] == [
        ("KY", "http_404"),
        ("KY", "ok"),
        ("OH", "ok"),
    ]
    assert rows[0]["final_url"] is None
    assert err == ""


def test_command_checks_only_the_named_states(run: Run) -> None:
    code, rows, _ = run("oh", "OH")
    assert code == 0
    assert [row["state"] for row in rows] == ["OH"]


def test_command_rejects_unknown_state(run: Run) -> None:
    code, rows, err = run("OH", "PR")
    assert (code, rows) == (1, [])
    assert json.loads(err) == {"error": "unknown_state", "states": ["PR"]}


def test_command_reports_a_bad_file(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken() -> None:
        raise ConfigError(["KY.note: missing"])

    monkeypatch.setattr(registry, "load_registry", broken)
    assert cli.main(["check-sources"]) == 1
    out = capsys.readouterr()
    assert out.out == ""
    assert json.loads(out.err) == {
        "error": "registry",
        "problems": ["KY.note: missing"],
    }
