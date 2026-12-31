import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import fields, replace
from datetime import date, timedelta
from hashlib import sha256
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from conftest import FixtureServer, Route

from cmprp import cli, fetch_all, registry
from cmprp.config import ConfigError
from cmprp.fetch import FetchError, PageResult, fetch_page
from cmprp.fetch.text import decode_html, html_to_text, main_text
from cmprp.fetch_all import Record, Store, StoreError, page_main_text, summarize
from cmprp.locks import HighLockBusy
from cmprp.registry import Entry

STATES = Path(__file__).parent / "fixtures" / "states"
WEEK1, WEEK2 = date(2027, 1, 4), date(2027, 1, 11)
KY, KY_PDF = "https://ky.gov/cmp", "https://ky.gov/form.pdf"
OH = "https://oh.gov/cmp"
FL = "https://ahca.myflorida.com/cmp"
CMS = "https://www.cms.gov/cmp"
WORDS = "Nursing homes may apply for a grant. " * 10
CMP = "Civil money penalty funds. " + WORDS

Answer = str | tuple[str, str]  # an error kind, HTML, or HTML and the final URL


def entry(state: str, *urls: str, **changes: Any) -> Entry:
    page = urls[0] if urls and state != "US" else None
    has_page = None if state == "US" else bool(urls)
    return Entry(
        state, urls, WEEK1, has_public_page=has_page, program_page_url=page, **changes
    )


class World:
    """A fake web, clock and store."""

    def __init__(self, root: Path) -> None:
        self.root = root / "store"
        self.snapshots = root / "snapshots"
        self.now = 0.0
        self.answers: dict[str, Answer | list[Answer]] = {
            KY: f"<main>{CMP}</main>",
            KY_PDF: f"<p>{CMP}</p>",
            OH: f"<main>{CMP}</main>",
            FL: f"<main>{CMP}</main>",
            CMS: f"<main>{CMP}</main>",
        }
        self.registry = {
            "KY": entry("KY", KY, KY_PDF),
            "OH": entry("OH", OH),
            "FL": entry("FL", FL),
            "VT": entry("VT"),
            "US": entry("US", CMS),
        }
        self.calls: list[tuple[str, float]] = []
        self.rendered: list[str] = []

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def fetch(self, url: str, *, always_render: bool = False) -> PageResult:
        self.calls.append((url, self.now))
        self.now += 0.5
        if always_render:
            self.rendered.append(url)
        answer = self.answers[url]
        if isinstance(answer, list):
            answer = answer.pop(0)
        if isinstance(answer, str) and "<" not in answer:
            raise FetchError(answer, url)
        html, final_url = answer if isinstance(answer, tuple) else (answer, url)
        folder = self.snapshots / str(len(self.calls))
        folder.mkdir(parents=True)
        (folder / "page.html").write_text(html, encoding="utf-8")
        method = "pdf" if url.endswith(".pdf") else "http"
        text = html_to_text(html)
        return PageResult(url, final_url, "", method, text, "", "", folder, [])

    def stream(self, *states: str, day: date = WEEK1) -> Iterator[Record]:
        return fetch_all.fetch_all(
            self.registry,
            states or tuple(self.registry),
            Store(self.root),
            day,
            fetch=self.fetch,
            sleep=self.sleep,
            clock=lambda: self.now,
        )

    def run(self, *states: str, day: date = WEEK1) -> dict[str, Record]:
        return {record.url: record for record in self.stream(*states, day=day)}

    def text(self, state: str, url: str) -> str:
        name = sha256(url.encode()).hexdigest()
        return (self.root / "pages" / state / f"{name}.txt").read_text("utf-8")

    def index(self) -> dict[str, dict[str, Any]]:
        rows = json.loads((self.root / "fetch.json").read_text("utf-8"))["sources"]
        return {row["url"]: row for row in rows}

    def files(self) -> dict[str, tuple[bytes, int]]:
        return {
            str(path): (path.read_bytes(), path.stat().st_ino)
            for path in self.root.rglob("*.txt")
        }


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


# Results


def test_first_run_saves_text_and_record(world: World) -> None:
    record = world.run()[KY]
    text = world.text("KY", KY)
    assert text == CMP.strip()
    assert record == Record(
        state="KY",
        url=KY,
        final_url=KY,
        result="ok",
        attempts=1,
        method="http",
        last_ok="2027-01-04",
        sha256=sha256(text.encode()).hexdigest(),
        changed=True,
        cmp_in="main",
    )
    assert world.index()[KY]["sha256"] == record.sha256
    assert not list(world.root.rglob("*.new"))


def test_second_run_on_unchanged_pages_rewrites_nothing(world: World) -> None:
    world.run()
    before = world.files()
    records = world.run(day=WEEK2)
    assert not any(record.changed for record in records.values())
    assert {record.last_ok for record in records.values()} == {"2027-01-11"}
    assert world.files() == before


def test_changed_page_replaces_the_text(world: World) -> None:
    world.run()
    world.answers[KY] = f"<main>{CMP} Due May 1.</main>"
    assert world.run(day=WEEK2)[KY].changed
    assert world.text("KY", KY).endswith("Due May 1.")


@pytest.mark.parametrize(
    "kind", ["http_404", "redirect_loop", "bad_redirect", "too_large", "pdf_parse"]
)
def test_failure_is_final_and_keeps_the_good_text(world: World, kind: str) -> None:
    good = world.run()[KY]
    before = world.files()
    world.answers[KY] = kind
    record = world.run(day=WEEK2)[KY]
    assert (record.result, record.attempts, record.changed) == (kind, 1, False)
    assert (record.last_ok, record.sha256) == ("2027-01-04", good.sha256)
    assert record.cmp_in == "main"
    assert world.files() == before


def test_page_with_only_menus_is_empty(world: World) -> None:
    world.answers[KY] = f"<nav>{WORDS}</nav><p>Loading</p>"
    record = world.run()[KY]
    assert (record.result, record.attempts) == ("empty", 1)


@pytest.mark.parametrize("kind", ["http_4xx", "http_5xx", "timeout", "connect"])
def test_second_try_works(world: World, kind: str) -> None:
    good = world.answers[KY]
    world.answers[KY] = [kind, good]
    record = world.run()[KY]
    assert (record.result, record.attempts) == ("ok", 2)
    urls = [url for url, _ in world.calls]
    assert urls == [KY, KY_PDF, OH, FL, CMS, KY]
    assert world.calls[-1][1] - (world.calls[0][1] + 0.5) == 300


def test_second_try_fails_again(world: World) -> None:
    world.run()
    world.answers[KY] = ["timeout", "http_404"]
    record = world.run(day=WEEK2)[KY]
    assert (record.result, record.attempts) == ("http_404", 2)
    assert record.last_ok == "2027-01-04"


def test_failure_on_the_first_ever_run_is_missing(world: World) -> None:
    world.answers[KY] = "http_404"
    records = world.run()
    record = records[KY]
    assert (record.last_ok, record.sha256, record.changed) == (None, None, False)
    summary = summarize(world.registry, world.registry, records.values())
    assert summary["missing"] == [{"state": "KY", "url": KY}]
    assert not list(world.root.glob(f"pages/KY/{sha256(KY.encode()).hexdigest()}*"))


def test_bot_check_is_off_site(world: World) -> None:
    world.run()
    wall = (f"<main>{CMP}</main>", "https://wall.example/?ip=192.0.2.1")
    world.answers[KY] = [wall, wall]
    record = world.run(day=WEEK2)[KY]
    assert (record.result, record.attempts) == ("off_site", 2)
    assert record.final_url == "https://wall.example/"
    assert record.last_ok == "2027-01-04"


@pytest.mark.parametrize("final", ["https://new.ky.gov/cmp", FL])
def test_redirect_to_another_official_host_is_good(world: World, final: str) -> None:
    world.answers[KY] = (f"<main>{CMP}</main>", final)
    record = world.run("KY")[KY]
    assert (record.result, record.final_url) == ("ok", final)


def test_host_that_only_looks_official_is_off_site(world: World) -> None:
    page = (f"<main>{CMP}</main>", "https://ky.gov.example/cmp")
    world.answers[KY] = [page, page]
    assert world.run()[KY].result == "off_site"


def test_content_lost(world: World) -> None:
    world.run()
    before = world.files()
    world.answers[KY] = f"<main>This page has moved. {WORDS}</main>"
    record = world.run(day=WEEK2)[KY]
    assert (record.result, record.attempts) == ("content_lost", 1)
    assert (record.last_ok, record.cmp_in) == ("2027-01-04", "main")
    assert world.files() == before


def test_error_page_with_a_program_link_in_the_menu_is_content_lost(
    world: World,
) -> None:
    world.run()
    world.answers[KY] = (
        f"<nav>Civil Money Penalty Program</nav><main>Page not found. {WORDS}</main>"
    )
    assert world.run(day=WEEK2)[KY].result == "content_lost"


def test_page_that_only_ever_had_the_link_stays_good(world: World) -> None:
    html = f"<nav>Civil Money Penalty Program</nav><main>{WORDS}</main>"
    world.answers[KY] = html
    first = world.run()[KY]
    assert (first.result, first.cmp_in) == ("ok", "menu")
    assert world.run(day=WEEK2)[KY].result == "ok"


def test_thin_page_with_a_long_sidebar_keeps_the_good_text(world: World) -> None:
    world.run()
    before = world.files()
    world.answers[KY] = (
        f"<main>Civil money penalty page loading<aside>{WORDS}</aside></main>"
    )
    assert world.run(day=WEEK2)[KY].result == "empty"
    assert world.files() == before


PLACE_PAGES = {
    "main": f"<main>{CMP}</main>",
    "side": f"<main>{WORDS}</main><aside>Civil money penalties</aside>",
    "menu": f"<main>{WORDS}</main><nav>Civil money penalties</nav>",
    None: f"<main>{WORDS}</main>",
}
STRENGTH = {"main": 3, "side": 2, "menu": 1, None: 0}


@pytest.mark.parametrize("new", PLACE_PAGES)
@pytest.mark.parametrize("old", PLACE_PAGES)
def test_mention_may_not_move_to_a_weaker_place(
    world: World, old: str | None, new: str | None
) -> None:
    world.answers[KY] = PLACE_PAGES[old]
    first = world.run()[KY]
    assert (first.result, first.cmp_in) == ("ok", old)
    before = world.files()
    world.answers[KY] = PLACE_PAGES[new].replace("Nursing", "All nursing")
    record = world.run(day=WEEK2)[KY]
    if STRENGTH[new] < STRENGTH[old]:
        assert (record.result, record.cmp_in) == ("content_lost", old)
        assert record.last_ok == "2027-01-04"
        assert world.files() == before
    else:
        assert (record.result, record.cmp_in, record.changed) == ("ok", new, True)


SIDES = ["aside", "address", "div role=complementary"]
MENUS = ["nav", "header", "footer"] + [
    f"div role={role}" for role in ("navigation", "banner", "search", "contentinfo")
]


def element(tag: str, content: str) -> str:
    return f"<{tag}>{content}</{tag.split()[0]}>"


@pytest.mark.parametrize("side", SIDES)
def test_error_page_with_a_program_link_in_the_sidebar_is_content_lost(
    world: World, side: str
) -> None:
    world.run()
    link = element(side, "Civil Money Penalty Program")
    world.answers[KY] = f"<main>Page not found. {WORDS}</main>{link}"
    assert world.run(day=WEEK2)[KY].result == "content_lost"


@pytest.mark.parametrize("side", SIDES)
@pytest.mark.parametrize("menu", MENUS)
def test_sidebar_in_a_menu_counts_as_the_menu(menu: str, side: str) -> None:
    link = element(side, "Civil money penalties")
    main = f"<main>{WORDS}</main>"
    for html in (
        f"<{menu}>{link}{main}",  # unclosed: holds main
        f"<{menu}>{main}{link}",
        f"<{menu}><main>{WORDS}{link}</main>",
        f"<aside><{menu}>{main}{link}",
        element(menu, link) + main,
        main + element(menu, link),
        main + element("aside", element(menu, link)),
    ):
        assert main_text(html, 200) == (html_to_text(html), "menu")


@pytest.mark.parametrize("side", SIDES)
def test_sidebar_around_or_inside_main_is_a_side(side: str) -> None:
    link = element(side, "Civil money penalties")
    for html in (
        f"<{side}>Civil money penalties<main>{WORDS}</main>",
        f"<main>{WORDS}{link}</main>",
        f"<main><header>{link}</header>{WORDS}</main>",
    ):
        text = f"{WORDS.strip()}\n\nCivil money penalties"
        assert main_text(html, 200) == (text, "side")


# Not a plain header: inside main it is content.
@pytest.mark.parametrize("wrapper", [t for t in MENUS + SIDES if t != "header"])
def test_wrapper_between_two_mains_is_not_main(wrapper: str) -> None:
    place = "side" if wrapper in SIDES else "menu"
    html = f"<main><{wrapper}>Civil money penalties<div role=main>{WORDS}"
    assert main_text(html, 200)[1] == place
    html = f"<main>Not found<{wrapper}>{CMP}<div role=main>Not found"
    assert main_text(html, 200) == ("", None)


def test_strongest_place_wins() -> None:
    parts = [f"<nav>{CMP}</nav>", f"<aside>{CMP}</aside>", f"<main>{CMP}</main>"]
    assert main_text("".join(parts), 200)[1] == "main"
    assert main_text(f"{parts[0]}{parts[1]}<main>{WORDS}</main>", 200)[1] == "side"
    title = "<title>Civil money penalties</title>"
    assert main_text(f"{title}<main>{WORDS}</main>", 200)[1] == "main"


def test_icon_title_in_a_menu_is_not_the_page_title() -> None:
    icon = "<nav><svg><title>Civil money penalties</title></svg></nav>"
    assert main_text(f"{icon}<main>{WORDS}</main>", 200)[1] == "menu"


def test_page_that_never_mentioned_penalties_may_change(world: World) -> None:
    world.answers[KY] = f"<main>{WORDS}</main>"
    world.run()
    world.answers[KY] = f"<main>New. {WORDS}</main>"
    record = world.run(day=WEEK2)[KY]
    assert (record.result, record.changed) == ("ok", True)


def test_summary(world: World) -> None:
    world.answers |= {KY_PDF: "http_404", OH: "http_404", CMS: "empty"}
    records = world.run()
    assert summarize(world.registry, world.registry, records.values()) == {
        "results": {"ok": 2, "http_404": 2, "empty": 1},
        # A failed PDF does not fail KY.
        "fetch_status": {
            "ok": ["KY", "FL"],
            "failed": ["OH"],
            "no_public_page": ["VT"],
        },
        "missing": [
            {"state": "KY", "url": KY_PDF},
            {"state": "OH", "url": OH},
            {"state": "US", "url": CMS},
        ],
    }


def test_stand_in_decides_until_the_program_page_loads(world: World) -> None:
    def status(day: date) -> str:
        records = world.run(day=day)
        found = summarize(world.registry, world.registry, records.values())
        return next(key for key, v in found["fetch_status"].items() if "KY" in v)

    world.registry["KY"] = replace(entry("KY", KY, KY_PDF), stand_in=KY_PDF)
    page = world.answers[KY]
    world.answers[KY] = "http_404"
    assert status(WEEK1) == "ok"
    world.answers[KY] = page
    assert status(WEEK2) == "ok"
    world.answers[KY] = "http_404"
    assert status(WEEK2 + timedelta(days=7)) == "failed"


def test_waits_between_pages_on_one_host(world: World) -> None:
    world.answers[KY_PDF] = ["timeout", f"<p>{CMP}</p>"]
    world.answers[KY] = ["timeout", f"<p>{CMP}</p>"]
    world.run()
    ky = [start for url, start in world.calls if url.startswith("https://ky.gov")]
    assert all(b - (a + 0.5) >= 1 for a, b in pairwise(ky))
    assert len(ky) == 4


def test_browser_state_is_always_rendered(world: World) -> None:
    world.registry["OH"] = entry("OH", OH, browser=True)
    world.run()
    assert world.rendered == [OH]


# Store


def test_run_for_one_state_leaves_the_others(world: World) -> None:
    world.run()
    before = world.index()
    world.answers |= {KY: f"<main>New. {CMP}</main>", OH: "http_404"}
    assert set(world.run("KY", day=WEEK2)) == {KY, KY_PDF}
    after = world.index()
    assert after[KY] != before[KY]
    assert {u: after[u] for u in (OH, FL, CMS)} == {u: before[u] for u in (OH, FL, CMS)}


def test_source_removed_from_the_registry_is_forgotten(world: World) -> None:
    world.run()
    world.registry["KY"] = entry("KY", KY)
    world.run("OH", day=WEEK2)
    assert KY_PDF in world.index()
    world.run("KY", day=WEEK2)
    assert KY_PDF not in world.index()
    assert len(list((world.root / "pages" / "KY").iterdir())) == 1


def test_stopped_run_leaves_each_source_old_or_new(world: World) -> None:
    world.run()
    for url in (KY, KY_PDF, OH, FL, CMS):
        world.answers[url] = f"<main>New. {CMP}</main>"
    world.answers[KY] = "timeout"  # waits for its second try
    stream = world.stream(day=WEEK2)
    assert [next(stream).url, next(stream).url] == [KY_PDF, OH]
    stream.close()
    index = world.index()
    new = {url for url, row in index.items() if row["last_ok"] == "2027-01-11"}
    assert new == {KY_PDF, OH}
    assert index[KY]["result"] == "ok"
    for url, row in index.items():
        text = world.text(row["state"], url)
        assert text.startswith("New.") == (url in new)
        assert sha256(text.encode()).hexdigest() == row["sha256"]


@pytest.mark.parametrize(("stop_at", "is_new"), [(1, False), (2, True)])
def test_stop_inside_a_save(
    world: World, monkeypatch: pytest.MonkeyPatch, stop_at: int, is_new: bool
) -> None:
    """Killed before the index is moved, or between the index and the text."""
    old = world.run()[KY]
    text = f"New. {CMP}"
    record = Record(
        **{
            **vars(old),
            "last_ok": "2027-01-11",
            "sha256": sha256(text.encode()).hexdigest(),
        }
    )
    store = Store(world.root)
    real, moves = os.replace, []

    def stop(src: Path, dst: Path) -> None:
        moves.append(dst)
        if len(moves) == stop_at:
            raise KeyboardInterrupt
        real(src, dst)

    monkeypatch.setattr(os, "replace", stop)
    with pytest.raises(KeyboardInterrupt):
        store.save(record, text)
    monkeypatch.undo()
    assert Store(world.root).records["KY", KY] == (record if is_new else old)
    assert world.text("KY", KY).startswith("New.") == is_new
    assert not list((world.root / "pages").rglob("*.new"))


def drop_first_record(text: str) -> str:
    data = json.loads(text)
    return json.dumps({**data, "sources": data["sources"][1:]})


def repeat_first_record(text: str) -> str:
    data = json.loads(text)
    return json.dumps({**data, "sources": [data["sources"][0], *data["sources"]]})


@pytest.mark.parametrize("removed", [1, 2])
def test_stop_at_every_step_of_pruning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, removed: int
) -> None:
    """The last case removes every record in the store."""
    old, new = {("KY", KY), ("KY", KY_PDF)}, {("KY", KY)} if removed == 1 else set()
    entries = [entry("KY", *(url for _, url in new))]
    outcomes = []
    for stop_at in range(1, 20):
        world = World(tmp_path / str(stop_at))
        world.run("KY")
        store, steps = Store(world.root), 0

        def step(real: Callable[..., Any], at: int = stop_at) -> Callable[..., Any]:
            def call(*args: Any, **kwargs: Any) -> Any:
                nonlocal steps
                steps += 1
                if steps == at:
                    raise KeyboardInterrupt
                return real(*args, **kwargs)

            return call

        with monkeypatch.context() as patch:
            patch.setattr(os, "replace", step(os.replace))
            patch.setattr(Path, "write_text", step(Path.write_text))
            patch.setattr(Path, "unlink", step(Path.unlink))
            try:
                store.prune(entries)
                stopped = False
            except KeyboardInterrupt:
                stopped = True
        reopened = Store(world.root)
        assert set(reopened.records) in (old, new)
        saved = {path for path in world.root.glob("pages/*/*")}
        assert saved == {reopened.path(*key) for key in reopened.records}
        outcomes.append(set(reopened.records))
        reopened.prune(entries)
        assert set(Store(world.root).records) == new
        if not stopped:
            break
    # Set aside, write and move the index, delete; then one run without a stop.
    assert len(outcomes) == 2 * removed + 3
    assert outcomes == [old] * (removed + 2) + [new] * (removed + 1)


@pytest.mark.parametrize(
    "damage",
    [
        lambda text: text[: len(text) // 2],
        lambda text: "",
        lambda text: "[]",
        lambda text: '{"sources": []}',
        lambda text: json.dumps({"sources": json.loads(text)["sources"]}),
        lambda text: text.replace('"sha256": "', '"sha256": "0', 1),
        lambda text: drop_first_record(text),
        lambda text: repeat_first_record(text),
    ],
)
def test_damaged_index_is_an_error(world: World, damage: Callable[[str], str]) -> None:
    world.run()
    before = world.files()
    index = world.root / "fetch.json"
    index.write_text(damage(index.read_text("utf-8")), encoding="utf-8")
    with pytest.raises(StoreError):
        world.run()
    assert world.files() == before


CHANGES = {
    "state": "OH",
    "url": "https://ky.gov/other",
    "final_url": None,
    "result": "http_404",
    "attempts": 2,
    "method": "pdf",
    "last_ok": "2027-01-05",
    "sha256": None,
    "changed": False,
    "cmp_in": "menu",
}


@pytest.mark.parametrize("name", [field.name for field in fields(Record)])
def test_any_changed_field_is_an_error(world: World, name: str) -> None:
    world.run()
    before = world.files()
    index = world.root / "fetch.json"
    data = json.loads(index.read_text("utf-8"))
    row = next(row for row in data["sources"] if row["url"] == KY)
    assert row[name] != CHANGES[name]
    row[name] = CHANGES[name]
    index.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(StoreError, match=r"fetch\.json is damaged"):
        Store(world.root)
    assert world.files() == before


def test_missing_index_or_text_is_an_error(world: World) -> None:
    world.run()
    text = next(world.root.glob("pages/KY/*.txt"))
    saved = text.read_bytes()
    text.write_bytes(saved + b"x")
    with pytest.raises(StoreError):
        Store(world.root)
    text.write_bytes(saved)
    Store(world.root)
    (world.root / "fetch.json").unlink()
    with pytest.raises(StoreError):
        Store(world.root)


# Main text


def test_main_is_used() -> None:
    html = (
        "<title>CMP grants</title><header>Agency</header><div>Alert</div>"
        f"<main><nav>On this page</nav><h1>Apply</h1><p>{CMP}</p></main>"
        "<footer>Contact</footer>"
    )
    text = f"CMP grants\n\nApply\n\n{CMP.strip()}\n\nContact"
    assert main_text(html, 200) == (text, "main")


@pytest.mark.parametrize("tag", ["div role=main", "article"])
def test_role_main_and_single_article_are_used(tag: str) -> None:
    html = f"<div>Alert</div><{tag}>{CMP}</{tag.split()[0]}>"
    assert main_text(html, 200) == (CMP.strip(), "main")


def test_without_main_the_rest_of_the_body_is_used() -> None:
    html = (
        f"<body><nav>Menu</nav><div>{CMP}</div><p>End</p><footer>Foot</footer></body>"
    )
    assert main_text(html, 200) == (f"{CMP.strip()}\n\nEnd\n\nFoot", "main")


def test_short_main_or_several_articles_use_the_body() -> None:
    assert main_text(f"<main>Hi</main><p>{CMP}</p>", 200)[0].startswith("Hi\n\nCivil")
    html = f"<article>{CMP}</article><article>Two</article><p>End</p>"
    assert main_text(html, 200)[0].endswith("Two\n\nEnd")


def test_menus_marked_by_role_only() -> None:
    roles = ("navigation", "banner", "search", "Navigation menu")
    menus = "".join(f"<div role='{role}'>Gone</div>" for role in roles)
    assert main_text(f"{menus}<p>{CMP}</p>", 200) == (CMP.strip(), "main")


@pytest.mark.parametrize(
    "contact",
    [
        "<footer><nav>Links</nav>1 State St</footer>",
        "<div role=contentinfo>1 State St</div>",
        "<address>1 State St</address>",
        "<aside><nav>Links</nav>1 State St</aside>",
        "<div role=complementary>1 State St</div>",
    ],
)
def test_footers_and_sidebars_follow_the_main_text(contact: str) -> None:
    html = f"{contact}<p>Alert</p><main>{CMP}</main>"
    assert main_text(html, 200) == (f"{CMP.strip()}\n\n1 State St", "main")


@pytest.mark.parametrize("tag", ["main", "article"])
def test_header_inside_the_content_is_kept(tag: str) -> None:
    html = f"<header>Agency</header><{tag}><header>Opens May 1</header>{CMP}</{tag}>"
    assert main_text(html, 200) == (f"Opens May 1\n\n{CMP.strip()}", "main")


@pytest.mark.parametrize(
    "tag", ["footer", "aside", "address", "div role=complementary"]
)
@pytest.mark.parametrize("main", ["main", "article", "div"])
def test_extras_do_not_make_a_thin_page_good(tag: str, main: str) -> None:
    extra = f"<{tag}>{WORDS}</{tag.split()[0]}>"
    thin = "Civil money penalty page loading"
    assert main_text(f"<{main}>{thin}{extra}</{main}>", 200) == ("", None)
    assert main_text(f"<{main}>{thin}</{main}>{extra}", 200) == ("", None)


def test_menu_mention_does_not_make_a_thin_page_good() -> None:
    html = f"<nav>Civil money penalties {WORDS}</nav><main>Loading</main>"
    assert main_text(html, 200) == ("", None)


def test_sidebar_inside_main_moves_to_the_end() -> None:
    html = f"<main><aside>Call us</aside>{CMP}</main><footer>Foot</footer>"
    assert main_text(html, 200) == (f"{CMP.strip()}\n\nCall us\n\nFoot", "main")


@pytest.mark.parametrize("tag", ["aside", "address", "div role=complementary"])
def test_penalties_mentioned_in_a_sidebar_are_kept_content(tag: str) -> None:
    side = f"<{tag}>Civil money penalties</{tag.split()[0]}>"
    text = f"{WORDS.strip()}\n\nCivil money penalties"
    assert main_text(f"<main>{WORDS}</main>{side}", 200) == (text, "side")


def test_article_in_a_sidebar_is_not_the_main_text() -> None:
    html = f"<div>{CMP}</div><aside><article>News. {WORDS}</article></aside>"
    text = f"{CMP.strip()}\n\nNews. {WORDS.strip()}"
    assert main_text(html, 200) == (text, "main")


# How the page starts, and what of its "Around" is kept behind the main text.
WRAPPERS = [
    ("<aside>", True),
    ("<address>", True),
    ("<div role=complementary>", True),
    ("<footer>", True),
    ("<div role=contentinfo>", True),
    ("<nav>", False),
    ("<header>", False),
    ("<div role=navigation>", False),
    ("<div role=banner>", False),
    ("<div role=search>", False),
    ("<aside><header>", False),
]


@pytest.mark.parametrize("main", ["main", "div role=main"])
@pytest.mark.parametrize(("wrapper", "kept"), WRAPPERS)
def test_only_main_counts_inside_a_wrapper(wrapper: str, kept: bool, main: str) -> None:
    end = f"</{main.split()[0]}>"
    html = f"{wrapper}Around<{main}>{CMP}{end}"
    text = f"{CMP.strip()}\n\nAround" if kept else CMP.strip()
    assert main_text(html, 200) == (text, "main")
    thin = f"<{main}>Civil money penalty page loading{end}"
    for html in (
        f"{wrapper}{WORDS}{thin}",
        f"{wrapper}{thin}{WORDS}",
        f"<p>{WORDS}</p>{wrapper}{thin}",
        f"<title>{WORDS}</title>{wrapper}{thin}",
        f"{wrapper}{thin}<article>{WORDS}</article>",
    ):
        assert main_text(html, 200) == ("", None)


def test_penalties_mentioned_only_in_a_dropped_part() -> None:
    html = f"<title>T</title><header>Civil money penalties</header><main>{WORDS}</main>"
    text = f"T\n\nCivil money penalties\n\n{WORDS.strip()}"
    assert main_text(html, 200) == (text, "menu")


def test_nested_main_is_not_repeated_and_two_mains_are_joined() -> None:
    nested = f"<main><div role=main>{CMP}</div></main>"
    assert main_text(nested, 200) == (CMP.strip(), "main")
    two = f"<main>{CMP}</main><p>Between</p><main>Second</main>"
    assert main_text(two, 200) == (f"{CMP.strip()}\n\nSecond", "main")


@pytest.mark.parametrize("menu", ["<header>", "<div role=navigation>", "<nav><nav>"])
def test_unclosed_menu_does_not_swallow_main(menu: str) -> None:
    html = f"{menu}Agency<main>{CMP}</main>"
    assert main_text(html, 200) == (CMP.strip(), "main")


def test_unclosed_main_and_no_body() -> None:
    assert main_text(f"<p>Alert</p><main><p>{CMP}", 200) == (CMP.strip(), "main")
    assert main_text("", 200) == ("", None)


def test_pdf_text_is_used_whole(tmp_path: Path) -> None:
    for text, place in (("Text", None), (CMP, "main")):
        page = PageResult("u", "u", "", "pdf", text, "", "", tmp_path, [])
        assert page_main_text(page) == (text, place)


def test_unknown_charset_uses_the_full_text(tmp_path: Path) -> None:
    (tmp_path / "page.html").write_text("<p>Other</p>", encoding="utf-8")
    for text, place in (("Text", None), (CMP, "menu")):
        page = PageResult("u", "u", "", "http", text, "", "", tmp_path, [])
        assert page_main_text(page) == (text, place)


@pytest.mark.parametrize("charset", ["windows-1252", "utf-8", "iso-8859-1"])
def test_charset_from_the_header_is_found_again(
    server: FixtureServer, tmp_path: Path, charset: str
) -> None:
    html = f"<nav>Menu</nav><main>Café {CMP}</main>".encode(charset)
    server.routes["/a"] = Route(
        html, headers={"Content-Type": f"text/html; charset={charset}"}
    )
    page = fetch_page(server.url("/a"), snapshot_dir=tmp_path)
    assert page_main_text(page) == (f"Café {CMP}".strip(), "main")


def squash(text: str) -> str:
    return " ".join(text.split())


def quotes(node: Any) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("quote", "evidence_quote") and value:
                yield value
            else:
                yield from quotes(value)
    elif isinstance(node, list):
        for value in node:
            yield from quotes(value)


def saved_pages(state: Path) -> Iterator[tuple[str, str]]:
    """Full text and main text of each saved page, the state's own page first."""
    names = json.loads((state / "meta.json").read_text("utf-8")).get("sources", [])
    for folder in [state, *(state / "sources" / name for name in sorted(names))]:
        if not (folder / "text.txt").exists():
            continue
        full = (folder / "text.txt").read_text("utf-8")
        main = full
        for name in ("rendered.html", "page.html"):
            if (folder / name).exists():
                html = decode_html((folder / name).read_bytes(), None)
                assert squash(html_to_text(html)) == squash(full)
                main = main_text(html, 200)[0]
                break
        yield squash(full), squash(main)


def check_quotes(state: Path) -> int:
    """Every quote is in the main text of a page whose full text has it. An agency
    name can be on other pages in the menu only."""
    expected = json.loads((state / "expected.json").read_text("utf-8"))
    pages = list(saved_pages(state))
    found = [squash(quote) for quote in quotes(expected)]
    assert found
    for quote in found:
        kept = [quote in main for full, main in pages if quote in full]
        assert any(kept), f"{state.name}: {quote}"
    return len(found)


@pytest.mark.parametrize(
    "state",
    [path.parent for path in sorted(STATES.glob("*/expected.json"))],
    ids=lambda path: path.name,
)
def test_expected_quotes_stay_in_the_main_text(state: Path) -> None:
    check_quotes(state)


# Command

Run = Callable[..., tuple[int, list[dict[str, Any]], str]]


@pytest.fixture
def run(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Run:
    monkeypatch.setenv("MEMRUN_RUN_ID", "test")  # leave the shared lock alone
    monkeypatch.setattr(registry, "load_registry", lambda: world.registry)
    defaults = fetch_all.fetch_all.__kwdefaults__
    monkeypatch.setitem(defaults, "fetch", world.fetch)
    monkeypatch.setitem(defaults, "sleep", world.sleep)
    monkeypatch.setitem(defaults, "clock", lambda: world.now)

    def call(*args: str) -> tuple[int, list[dict[str, Any]], str]:
        base = ["fetch-all", "--store", str(world.root), "--run-date", "2027-01-04"]
        code = cli.main([*base, *args])
        out = capsys.readouterr()
        assert "Nursing homes" not in out.out + out.err
        return code, [json.loads(line) for line in out.out.splitlines()], out.err

    return call


def test_command_prints_sources_then_summary(world: World, run: Run) -> None:
    world.answers[OH] = "http_404"
    code, rows, err = run()
    assert (code, err) == (0, "")
    assert [row["url"] for row in rows[:-1]] == [KY, KY_PDF, OH, FL, CMS]
    assert rows[0] == world.index()[KY]
    assert rows[-1]["results"] == {"ok": 4, "http_404": 1}
    assert rows[-1]["fetch_status"]["failed"] == ["OH"]


def test_command_takes_states(run: Run) -> None:
    code, rows, _ = run("oh", "OH", "VT")
    assert code == 0
    assert [row["url"] for row in rows[:-1]] == [OH]
    assert rows[-1]["fetch_status"]["no_public_page"] == ["VT"]
    assert run("PR")[0] == 1


def test_command_cannot_run(
    world: World, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    run()
    (world.root / "fetch.json").write_text("{", encoding="utf-8")
    code, rows, err = run()
    assert (code, rows, json.loads(err)["error"]) == (1, [], "store")

    world.root = world.root.with_name("file")
    world.root.write_text("x", encoding="utf-8")
    code, rows, err = run()
    assert (code, rows, json.loads(err)["error"]) == (1, [], "store")

    def broken() -> None:
        raise ConfigError(["KY.note: missing"])

    monkeypatch.setattr(registry, "load_registry", broken)
    assert run()[0] == 1


def test_command_is_busy_when_the_lock_is_held(
    world: World, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    @contextmanager
    def held() -> Iterator[None]:
        raise HighLockBusy
        yield

    monkeypatch.setattr("cmprp.locks.high_lock", held)
    code, rows, err = run()
    assert (code, rows, json.loads(err)) == (75, [], {"error": "busy"})
    assert world.calls == []


def test_fetch_command_hides_a_private_query(
    server: FixtureServer, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    server.routes["/old"] = Route(status=302, headers={"Location": "/new?token=abc"})
    server.file("/new?token=abc", "basic.html", "text/html")
    assert cli.main(["fetch", server.url("/old"), "--snapshot-dir", str(tmp_path)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["final_url"] == server.url("/new")
    meta = json.loads((Path(out["snapshot_path"]) / "meta.json").read_text("utf-8"))
    assert meta["final_url"] == server.url("/new?token=abc")


def test_command_rejects_a_bad_date(run: Run) -> None:
    with pytest.raises(SystemExit):
        cli.main(["fetch-all", "--store", "x", "--run-date", "2027-02-30"])
