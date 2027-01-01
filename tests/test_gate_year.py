"""An ordinary year: real fetch, extract, build and gate, week after week.

Only the web and the model are fakes. Every page, name and address is invented.
"""

import json
import shutil
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_build import cap, federal, page, rule
from test_gate import (
    ADDRESS,
    CMS,
    COMFORT,
    MAILBOX,
    MAIN,
    REGISTRY,
    TRAINING,
    World,
    full_answer,
    small_answer,
    url,
)

from cmprp import gate
from cmprp.build import build, read_release
from cmprp.extract import extract_all
from cmprp.fetch import FetchError, PageResult
from cmprp.fetch_all import Store, fetch_all
from cmprp.llm import LLMError
from cmprp.registry import STATE_NAMES, Entry

START = date(2027, 1, 4)
MORE = "\nCivil money penalty funds pay for it. " + "Nursing homes may apply. " * 10
SMALL = "Office of Resident Care\nA budget is required."
NEW_MAILBOX = "cmpprogram@health.example.gov"


def swap(data: Any, *pairs: tuple[str, str]) -> Any:
    text = json.dumps(data)
    for old, new in pairs:
        assert old in text
        text = text.replace(old, new)
    return json.loads(text)


class Year:
    def __init__(self, root: Path) -> None:
        self.root, self.day = root, START - timedelta(days=7)
        self.registry = {
            # Most states have no page here: they only have to be present.
            state: Entry(state, (), START, "", name, False)
            for state, name in STATE_NAMES.items()
        }
        self.registry["US"] = REGISTRY["US"]
        self.web: dict[str, str] = {CMS: "Name the homes in the form."}
        self.answers: dict[str, dict | str] = {}
        self.week = 0
        World(root).scored()
        (root / "store").mkdir()
        (root / "in").mkdir()

    def has(self, state: str, text: str, answer: dict) -> None:
        self.registry[state] = REGISTRY[state]
        self.web[url(state)], self.answers[state] = text, answer

    def fetch(self, address: str, **_: Any) -> PageResult:
        text = self.web[address]
        if " " not in text:
            raise FetchError(text, address)
        return PageResult(
            *(address, address, "", "pdf", text + MORE, "", "", Path(), [])
        )

    def extract(self, _role: str, _prompt: str, text: str, _check: Any) -> Any:
        state = next(s for s in self.answers if f"//{s.lower()}.example" in text)
        answer = self.answers[state]
        if isinstance(answer, str):
            raise LLMError(answer, "extract", "example/model-1")
        return SimpleNamespace(
            answer=answer,
            fallback_error=None,
            extracted_by="example/model-1",
            **dict.fromkeys(("input_tokens", "cached_tokens", "output_tokens"), 0),
        )

    def run(self) -> dict:
        """One Monday. Returns what the gate says."""
        self.day += timedelta(days=7)
        self.week += 1
        store, inputs = self.root / "store", self.root / "in"
        list(
            fetch_all(
                self.registry,
                tuple(self.registry),
                Store(store),
                self.day,
                fetch=self.fetch,
                sleep=lambda _seconds: None,
                clock=lambda: 0.0,
            )
        )
        states = [state for state in self.registry if state != "US"]
        budget = SimpleNamespace(spent=Decimal(0))
        model = SimpleNamespace(extract=self.extract)
        list(
            extract_all(
                *(self.registry, states, Store(store), inputs, self.day, model),
                *(budget, "prompt", "0" * 64),
            )
        )
        flags = {"requirements": [True], "evidence": []}
        rules = [rule("Name the homes.", quote="Name the homes")]
        record = federal(page(caps=[cap()], rules=rules, verified=flags))
        record["pages"][0]["source_url"] = CMS
        (inputs / "US.json").write_text(json.dumps(record), encoding="utf-8")
        shutil.copytree(inputs, self.root / f"in-{self.week}")
        last = self.week - 1
        previous = (self.root / f"out-{last}", self.root / f"in-{last}") if last else ()
        build(inputs, self.out, self.day, previous[0] if last else None)
        paths = (self.out, inputs, store, self.root / "report.json")
        return gate.judge(gate.load(*paths, self.day, *previous))

    @property
    def out(self) -> Path:
        return self.root / f"out-{self.week}"

    def passes(self, *warnings: tuple[str, str]) -> None:
        result = self.run()
        assert result["problems"] == [], f"week {self.week}"
        found = {(w["reason"], w["state"]) for w in result["warnings"]}
        assert found == set(warnings), f"week {self.week}"

    def grants(self, state: str) -> dict[str, dict]:
        rows = read_release(self.out).grants.values()
        return {row["title"]: row for row in rows if row["state_abb"] == state}


@pytest.fixture
def year(tmp_path, monkeypatch) -> Year:
    year = Year(tmp_path)
    monkeypatch.setattr(gate, "DEFAULT_FIXTURES", tmp_path / "fx")
    year.has("KY", MAIN, full_answer())
    year.has("OH", MAIN, full_answer())
    year.has("TN", SMALL, small_answer())
    year.passes()
    return year


def test_nothing_changes_and_grants_close(year):
    for _ in range(12):
        year.passes()
    assert year.grants("KY")[COMFORT]["status"] == "open"
    year.passes()  # April 5: the closing of March 31 has passed
    assert year.grants("KY")[COMFORT]["status"] == "closed"
    changes = (year.out / "changes.csv").read_text()
    assert "closed,KY" in changes and "status,open,closed" in changes


def test_yearly_dates_roll_over(year):
    dates = "accepted from January 4, 2027 to March 31, 2027"
    yearly = "accepted from January 4 to March 31"
    year.web[url("KY")] = MAIN.replace(dates, yearly)
    year.answers["KY"] = swap(full_answer(), (dates, yearly))
    seen = set()
    for _ in range(54):
        result = year.run()
        assert result["problems"] == [], f"week {year.week}"
        seen.add(str(year.grants("KY")[COMFORT]["close_date"]))
    assert seen == {"2027-03-31", "2028-03-31"}


@pytest.mark.parametrize("error", ["http_4xx", "http_5xx", "timeout"])
def test_failed_state_keeps_its_data_and_comes_back(year, error):
    good, year.web[url("OH")] = year.web[url("OH")], error
    for _ in range(4):
        year.passes(("failed", "OH"))
        assert year.grants("OH")[COMFORT]["last_checked"] == START
    year.web[url("OH")] = good
    year.passes()
    assert year.grants("OH")[COMFORT]["last_checked"] == year.day


def test_state_that_never_loaded_starts_to(year):
    year.has("WY", "timeout", full_answer())
    year.passes(("failed", "WY"))
    year.web[url("WY")] = MAIN
    year.passes()
    assert len(year.grants("WY")) == 2


def test_page_disappears_and_comes_back(year):
    entry = year.registry["OH"]
    year.registry["OH"] = Entry("OH", (), START, "", "Ohio", False)
    year.passes(("fewer_grants", "OH"), ("fewer_rules", "OH"))
    year.passes()
    year.registry["OH"] = entry
    year.passes()
    assert len(year.grants("OH")) == 2


def test_stand_in_hands_over_to_the_program_page(year):
    program, form = url("WY"), "https://wy.example.gov/form.pdf"
    year.has("WY", "http_4xx", full_answer())
    year.registry["WY"] = replace(
        REGISTRY["WY"], sources=(program, form), stand_in=form
    )
    year.web[form] = MAIN
    year.passes()
    assert year.grants("WY")[COMFORT]["source_url"] == form
    year.web[program] = MAIN + "Welcome."
    year.passes()
    assert year.grants("WY")[COMFORT]["source_url"] == program
    year.web[form] = "http_4xx"
    year.passes()
    year.registry["WY"] = REGISTRY["WY"]  # the form is no longer listed
    year.passes()


def test_program_page_moves_and_the_new_one_does_not_load_yet(year):
    """The old page is pruned from the store: no text of the state is left."""
    new = "https://oh.example.gov/new"
    year.registry["OH"] = replace(REGISTRY["OH"], sources=(new,), program_page_url=new)
    year.web[new] = "timeout"
    year.passes(("failed", "OH"))
    year.passes(("failed", "OH"))
    year.web[new] = MAIN
    year.passes()
    assert year.grants("OH")[COMFORT]["source_url"] == new


def test_renamed_title(year):
    new = "Resident Comfort and Care Grant"
    year.web[url("KY")] = MAIN.replace(COMFORT, new)
    year.answers["KY"] = swap(full_answer(), (COMFORT, new))
    year.passes()
    assert f"title,{COMFORT},{new}" in (year.out / "changes.csv").read_text()
    year.passes()


def test_corrected_contacts(year):
    address = ADDRESS.replace("5 Elm Dr", "7 Oak Avenue")
    pairs = (MAILBOX, NEW_MAILBOX), (ADDRESS, address)
    text = MAIN
    for old, new in pairs:
        text = text.replace(old, new)
    year.web[url("KY")] = text
    year.answers["KY"] = swap(full_answer(), *pairs)
    year.passes()
    assert year.grants("KY")[COMFORT]["application_contact"] == NEW_MAILBOX
    changes = (year.out / "changes.csv").read_text()
    assert NEW_MAILBOX in changes and MAILBOX not in changes


@pytest.mark.parametrize("error", ["invalid_answer", "timeout"])
def test_model_fails_after_the_contacts_on_the_page_changed(year, error):
    """The state keeps its old data; today's text no longer shows the old mailbox."""
    year.web[url("KY")] = MAIN.replace(MAILBOX, NEW_MAILBOX)
    year.answers["KY"] = error
    year.passes(("failed", "KY"))
    assert year.grants("KY")[COMFORT]["application_contact"] == MAILBOX


def test_grant_is_dropped_from_its_page_and_a_new_one_comes(year):
    answer = full_answer()
    answer["opportunities"].pop()
    answer["evidence"] = [
        e for e in answer["evidence"] if e["opportunity_indexes"] != [1]
    ]
    year.web[url("KY")] = MAIN.replace(TRAINING, "Closed program")
    year.answers["KY"] = answer
    result = year.run()
    assert result["problems"] == []
    assert ("fewer_grants", "KY") in {
        (w["reason"], w["state"]) for w in result["warnings"]
    }
    year.web[url("KY")], year.answers["KY"] = MAIN, full_answer()
    year.passes()


def test_rule_with_an_acronym_that_only_the_old_page_explained(year):
    """The known false block: the state keeps old data, its page changed, and neither
    the new text nor a kept quote explains the acronym."""
    long = "Office of Resident Care Expenses (ORCE)"
    text = SMALL + f"\nThe {long} decides.\nContact ORCE with questions."
    answer = small_answer()
    answer["requirements"].append(rule("Ask first.", "other", "Contact ORCE with"))
    year.web[url("TN")], year.answers["TN"] = text, answer
    year.passes()
    year.web[url("TN")], year.answers["TN"] = SMALL + "\nNew.", "timeout"
    result = year.run()
    assert {(p["check"], p["reason"], p["state"]) for p in result["problems"]} == {
        ("people", "person", "TN")
    }
