"""Quality gate: releases of the real build, then one thing broken at a time.

Every page, name and address is invented.
"""

import copy
import json
import shutil
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from test_build import cap, federal, opportunity, page, quote, rule
from test_eval import EXPECTED, make_fixtures, make_preds
from test_evidence import ALL_STATES, STATES, without_lost_rules

from cmprp import cli, gate
from cmprp.build import build, read_release, write_table
from cmprp.changes import find_changes, to_csv, to_feed
from cmprp.eval import SELECTED, run_eval
from cmprp.extract import _saved_pages, extract_all
from cmprp.fetch_all import Record, Store
from cmprp.people import code_shows_contact
from cmprp.registry import STATE_NAMES, Entry
from cmprp.schema import KEYS, load_columns

WEEK1, WEEK2 = "2027-01-04", "2027-01-11"
CMS = "https://www.cms.gov/cmp"
SECRET = "Zebediah"  # an invented first name: must never be printed
PERSON = f"Contact {SECRET} Quagmire for help."
MAILBOX = "cmpgrants@health.example.gov"
ADDRESS = "Office of Grants, 5 Elm Dr, Exampleville, KY 40000"
COMFORT, TRAINING = "Resident Comfort Grant", "Staff Training Grant"
OPEN = "Applications are accepted from January 4, 2027 to March 31, 2027."
MAIN = f"""Civil Money Penalty Program
{COMFORT}
Office of Resident Care
Awards from $1,000 to $50,000 per project.
{OPEN}
Please send the form to {MAILBOX} for review.
{TRAINING}
Awards of up to $4,000 per project. Applications are due by June 30, 2027.
Mail it to {ADDRESS}
A budget is required. Questions go to {MAILBOX} at any time.
Letters of support are required.
"""
NO_CONTACT = dict.fromkeys(
    ("agency", "contact_email", "contact_phone", "mailing_address", "contact_page_url")
)


def url(state: str) -> str:
    return CMS if state == "US" else f"https://{state.lower()}.example.gov/cmp"


def entry(state: str) -> Entry:
    if state == "US":
        return Entry("US", (CMS,), date(2027, 1, 1))
    has_page = state != "VT"
    return Entry(
        state,
        (url(state),) if has_page else (),
        date(2027, 1, 1),
        state_name=STATE_NAMES[state],
        has_public_page=has_page,
        program_page_url=url(state) if has_page else None,
    )


REGISTRY = {state: entry(state) for state in (*STATE_NAMES, "US")}


def full_answer() -> dict:
    """Two grants with every kind of value: a range, an amount, both contacts."""
    comfort = opportunity(
        COMFORT,
        administering_agency="Office of Resident Care",
        intake_type="annual_cycle",
        funding_min=1000,
        application_contact=MAILBOX,
    )
    training = opportunity(
        TRAINING,
        administering_agency=None,
        intake_type=None,
        funding_max=4000,
        application_method="mail",
        application_contact=ADDRESS,
    )
    return {
        "opportunities": [comfort, training],
        "requirements": [
            rule(quote="A budget is required.", grants=[0]),
            rule("Questions go to the office.", "other", f"Questions go to {MAILBOX}"),
            rule("Add letters.", "required_document", "Letters of support are"),
        ],
        "state": NO_CONTACT
        | {
            "agency": "Office of Resident Care",
            "contact_email": MAILBOX,
            "mailing_address": ADDRESS,
        },
        "evidence": [
            quote("title", COMFORT, [0]),
            quote("open_date", OPEN, [0]),  # the only quote of the closing too
            quote("funding_min", "from $1,000 to $50,000", [0]),
            quote("funding_max", "from $1,000 to $50,000", [0]),
            quote("application_contact", f"send the form to {MAILBOX}", [0]),
            quote("title", TRAINING, [1]),
            quote("close_date", "Applications are due by June 30, 2027.", [1]),
            quote("funding_min", "up to $4,000", [1]),
            quote("funding_max", "up to $4,000", [1]),
            quote("application_contact", f"Mail it to {ADDRESS}", [1]),
            quote("contact_email", f"Questions go to {MAILBOX}"),
            quote("mailing_address", f"Mail it to {ADDRESS}"),
        ],
        "federal_caps": [],
    }


def small_answer() -> dict:
    return {
        "opportunities": [],
        "requirements": [rule(quote="A budget is required.")],
        "state": NO_CONTACT | {"agency": "Office of Resident Care"},
        "evidence": [],
        "federal_caps": [],
    }


class Model:
    """Gives the prepared answer of each state, by the URL in the text."""

    def __init__(self, answers: dict[str, dict]) -> None:
        self.answers = answers

    def extract(self, _role: str, _prompt: str, text: str, _check: Any) -> Any:
        state = next(s for s in self.answers if f": {url(s)} ===" in text)
        return SimpleNamespace(
            answer=copy.deepcopy(self.answers[state]),
            fallback_error=None,
            extracted_by="example/model-1",
            input_tokens=0,
            cached_tokens=0,
            output_tokens=0,
        )


COUNTS = """
UPDATE states SET
    opportunity_count = (SELECT count(*) FROM opportunities AS o
        WHERE o.state_abb = states.state_abb),
    open_count = (SELECT count(*) FROM opportunities AS o
        WHERE o.state_abb = states.state_abb AND o.status = 'open')
"""
# What else sees the same mistake: a wrong contact no longer fits its quote.
ALSO = {
    "not_an_office": {"evidence"},
    "person_in_quote": {"evidence"},
    "quote_without_value": {"evidence"},
    "unknown_state": {"evidence"},
    "not_built_from_input": {"freshness", "people"},
    "no_page_text": {"drops"},
}


class World:
    """One or two weekly runs with the real extract, check and build."""

    def __init__(self, root: Path) -> None:
        self.root, self.day = root, WEEK1
        self.store, self.report = root / "store", root / "report.json"
        self.input, self.release = root / "in", root / "release"
        self.old_input, self.previous = root / "old-in", root / "old-release"
        self.fixtures = root / "fx"

    # Making a good release

    def fetched(self, texts: dict[str, str]) -> None:
        store = Store(self.store)
        for state, text in texts.items():
            digest = sha256(text.encode()).hexdigest()
            record = Record(
                state, url(state), result="ok", last_ok=self.day, sha256=digest
            )
            store.save(record, text)

    def extracted(self, answers: dict[str, dict], only: Any = STATE_NAMES) -> None:
        run = extract_all(
            REGISTRY,
            only,
            Store(self.store),
            self.input,
            date.fromisoformat(self.day),
            Model(answers),
            SimpleNamespace(spent=Decimal(0)),
            "prompt",
            "0" * 64,
        )
        assert {o.state for o in run if o.result == "failed"} <= {"WY"}
        caps = [cap(), cap("Another category", cap_per_facility_per_year=9000)]
        rules = [rule("Name the homes.", quote="Name the homes")]
        flags = {"requirements": [True], "evidence": []}
        record = federal(page(caps=caps, rules=rules, verified=flags))
        record["pages"][0]["source_url"] = CMS
        (self.input / "US.json").write_text(json.dumps(record), encoding="utf-8")

    def built(self) -> None:
        previous = self.previous if self.previous.exists() else None
        build(self.input, self.release, date.fromisoformat(self.day), previous)

    def next_week(self) -> None:
        shutil.copytree(self.release, self.previous)
        shutil.copytree(self.input, self.old_input)
        self.day = WEEK2

    def scored(self) -> None:
        """A real report and baseline, of answers with one mistake."""
        wrong = copy.deepcopy(EXPECTED)
        wrong["opportunities"][0]["funding_max"] = 40000
        for state in SELECTED:
            make_fixtures(self.root, state=state)
            make_preds(self.root, wrong, state=state)
        preds = self.root / "preds"
        assert run_eval(preds, self.fixtures, self.report, write_baseline=True) == 0

    # Changing a page

    def reads(self, state: str, pages: dict[str, str]) -> None:
        """The state was read from exactly these pages, by URL."""
        store = Store(self.store)
        store.prune([Entry(state, tuple(pages), date(2027, 1, 1))])
        hashes = {}
        for place, text in pages.items():
            hashes[place] = sha256(text.encode()).hexdigest()
            record = Record(
                state, place, result="ok", last_ok=self.day, sha256=hashes[place]
            )
            store.save(record, text)
        self.edit_json(
            self.input / f"{state}.json",
            lambda record: record["extracted_from"].update(pages=hashes),
        )

    # Breaking it

    def edit(self, *statements: str, count: bool = True) -> None:
        """Change the tables, and make the counts, CSV and change files follow."""
        with duckdb.connect(":memory:", config={"threads": 1}) as conn:
            for table in KEYS:
                path = self.release / f"{table}.parquet"
                conn.execute(
                    f"CREATE TABLE {table} AS FROM read_parquet(?)", [str(path)]
                )
            for statement in statements:
                assert conn.execute(statement).fetchall() != [(0,)], statement
            if count:
                conn.execute(COUNTS)
            for table in KEYS:
                for suffix in ("parquet", "csv"):
                    write_table(conn, table, self.release / f"{table}.{suffix}")
        self.follow()

    def follow(self) -> None:
        """Write the change files that belong to the tables, when those are valid."""
        try:
            new = read_release(self.release)
        except Exception:  # noqa: BLE001 - broken on purpose
            return
        old = read_release(self.previous) if self.previous.exists() else None
        day = date.fromisoformat(self.day)
        changes = find_changes(old, new, day)
        (self.release / "changes.csv").write_bytes(to_csv(changes).encode())
        feed = to_feed(old, new, changes, day)
        (self.release / "feed.xml").write_bytes(feed.encode())

    def change_previous(self, statement: str) -> None:
        with duckdb.connect(":memory:") as conn:
            path = self.previous / "opportunities.parquet"
            conn.execute(
                "CREATE TABLE opportunities AS FROM read_parquet(?)", [str(path)]
            )
            assert conn.execute(statement).fetchall() != [(0,)]
            write_table(conn, "opportunities", path)
        self.follow()

    def edit_json(self, path: Path, change: Callable[[dict], Any]) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        change(data)
        path.write_text(json.dumps(data), encoding="utf-8")

    # Asking the gate

    def args(self) -> list[str]:
        args = ["gate", "--release", str(self.release), "--input", str(self.input)]
        args += ["--store", str(self.store), "--eval", str(self.report)]
        args += ["--run-date", self.day]
        if self.previous.exists():
            args += ["--previous", str(self.previous)]
            args += ["--previous-input", str(self.old_input)]
        return args

    def judge(self) -> dict:
        previous = (self.previous, self.old_input) if self.previous.exists() else ()
        day = date.fromisoformat(self.day)
        paths = (self.release, self.input, self.store, self.report)
        result = gate.judge(gate.load(*paths, day, *previous))
        assert SECRET not in json.dumps(result)
        assert result["passed"] == (not result["problems"])
        return result

    def blocked(self, check: str, reason: str, **place: Any) -> None:
        """Only this check blocks, and one of its problems is this one."""
        found = self.judge()["problems"]
        assert {p["check"] for p in found} - ALSO.get(reason, set()) == {check}, found
        assert any(
            (p["check"], p["reason"]) == (check, reason) and place.items() <= p.items()
            for p in found
        ), found


@pytest.fixture(scope="module")
def made(tmp_path_factory) -> dict[str, Path]:
    """A good first release and a good second one."""
    root = tmp_path_factory.mktemp("gate")
    first = World(root / "first")
    states = [state for state in STATE_NAMES if state not in ("VT", "WY")]
    first.fetched(
        dict.fromkeys(states, "Office of Resident Care\nA budget is required.")
    )
    first.fetched({"KY": MAIN, "OH": MAIN, "US": "Name the homes in the form."})
    answers = {state: small_answer() for state in states}
    answers |= {"KY": full_answer(), "OH": full_answer()}
    first.extracted(answers)
    first.scored()
    first.built()

    second = World(root / "second")
    shutil.copytree(first.root, second.root)
    second.next_week()
    second.fetched(
        dict.fromkeys(states, "Office of Resident Care\nA budget is required.")
    )
    text = MAIN.replace("$50,000", "$60,000").replace(COMFORT, "Resident Care Grant")
    second.fetched({"KY": text, "OH": MAIN})
    changed = json.loads(
        json.dumps(full_answer())
        .replace("50,000", "60,000")
        .replace("50000", "60000")
        .replace(COMFORT, "Resident Care Grant")
    )
    second.extracted(answers | {"KY": changed})
    # TN could not be fetched for weeks and keeps its data.
    for folder in (second.input, second.old_input):
        second.edit_json(
            folder / "TN.json",
            lambda r: r.update(fetch_status="failed", last_checked="2026-11-02"),
        )
    second.built()
    return {"first": first.root, "second": second.root}


@pytest.fixture
def open_world(made, tmp_path, monkeypatch) -> Callable[[str], World]:
    def copy_of(name: str) -> World:
        root = tmp_path / name
        shutil.copytree(made[name], root)
        world = World(root)
        world.day = WEEK1 if name == "first" else WEEK2
        monkeypatch.setattr(gate, "DEFAULT_FIXTURES", world.fixtures)
        return world

    return copy_of


@pytest.fixture
def first(open_world) -> World:
    return open_world("first")


@pytest.fixture
def second(open_world) -> World:
    return open_world("second")


# A good release passes


def test_good_first_release_passes(first):
    result = first.judge()
    assert result["problems"] == []
    assert (result["passed"], result["first_release"]) == (True, True)
    assert [(w["reason"], w["state"]) for w in result["warnings"]] == [("failed", "WY")]


def test_good_second_release_passes_with_changes_and_old_data(second):
    result = second.judge()
    assert result["problems"] == []
    assert (result["passed"], result["first_release"]) == (True, False)
    reasons = {(w["reason"], w["state"]) for w in result["warnings"]}
    assert reasons == {("failed", "TN"), ("failed", "WY"), ("flagged", "KY")}
    changes = (second.release / "changes.csv").read_text()
    assert "title,Resident Comfort Grant,Resident Care Grant" in changes
    assert "funding_max,50000.00,60000.00" in changes


def test_good_release_holds_what_the_checks_are_about(first):
    """Otherwise the good release would pass because it is empty."""
    grants = duckdb.read_parquet(str(first.release / "opportunities.parquet"))
    rows = grants.select(
        "open_date_basis, close_date_basis, status, funding_source, "
        "application_method, application_contact"
    )
    assert set(rows.fetchall()) == {
        ("stated", "stated", "open", "state_stated", "email", MAILBOX),
        ("unknown", "stated", "unknown", "state_stated", "mail", ADDRESS),
    }
    contacts = duckdb.read_parquet(str(first.release / "states.parquet"))
    kept = contacts.filter("contact_email IS NOT NULL AND mailing_address IS NOT NULL")
    assert len(kept.fetchall()) == 2


def files(folder: Path) -> dict[str, tuple[bytes, int]]:
    return {
        str(p.relative_to(folder)): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in folder.rglob("*")
        if p.is_file()
    }


def test_command_prints_one_line_changes_nothing_and_repeats(second, capsys):
    before, outputs = files(second.root), []
    for _ in range(2):
        assert cli.main(second.args()) == 0
        out, err = capsys.readouterr()
        assert (err, out.count("\n")) == ("", 1)
        outputs.append(out)
    assert outputs[0] == outputs[1]
    assert set(json.loads(out)) == {"passed", "first_release", "problems", "warnings"}
    assert files(second.root) == before


# Each check blocks

KY = "state_abb = 'KY'"
OFFICE = f"{KY} AND title = '{COMFORT}'"
BROKEN = [
    # coverage
    ("DELETE FROM states WHERE state_abb = 'WY'", "coverage", "missing", "WY", None),
    # dates
    (
        f"UPDATE opportunities SET status = 'upcoming' WHERE {OFFICE}",
        *("dates", "wrong_status", "KY", "status"),
    ),
    # evidence
    (
        "DELETE FROM evidence WHERE field = 'open_date'",
        *("evidence", "not_from_quotes", "KY", "open_date"),
    ),
    (
        "DELETE FROM evidence WHERE field = 'close_date'",
        *("evidence", "not_from_quotes", "KY", "close_date"),
    ),
    (
        # A quote of another day is no quote for this one.
        f"UPDATE opportunities SET close_date = '2027-03-30' WHERE {OFFICE}",
        *("evidence", "not_from_quotes", "KY", "close_date"),
    ),
    (
        "UPDATE evidence SET quote_verified = false WHERE field = 'title'",
        *("evidence", "not_verified", None, "quote"),
    ),
    (
        f"UPDATE requirements SET quote_verified = false WHERE {KY}",
        *("evidence", "not_verified", "KY", "evidence_quote"),
    ),
    (
        f"UPDATE opportunities SET open_date_basis = 'unknown' WHERE {OFFICE}",
        *("evidence", "wrong_basis", "KY", "open_date_basis"),
    ),
    (
        f"UPDATE opportunities SET funding_source = NULL WHERE {OFFICE}",
        *("evidence", "wrong_source", "KY", "funding_source"),
    ),
    (
        "DELETE FROM evidence WHERE field = 'funding_max' AND quote LIKE '%$4,000%'",
        *("evidence", "no_quote", "KY", "funding_max"),
    ),
    (
        "DELETE FROM evidence WHERE field = 'funding_min' AND quote LIKE '%$4,000%'",
        *("evidence", "no_quote", "KY", "funding_min"),
    ),
    (
        f"UPDATE opportunities SET funding_min = 1001 WHERE {OFFICE}",
        *("evidence", "no_quote", "KY", "funding_min"),
    ),
    # amounts
    ("DELETE FROM federal_caps", "amounts", "no_federal_cap", None, None),
    (
        "UPDATE federal_caps SET cap_per_facility_per_year = NULL",
        *("amounts", "no_federal_cap", None, None),
    ),
    (
        "UPDATE federal_caps SET multi_year_max = -1",
        *("amounts", "negative", None, "multi_year_max"),
    ),
    (
        (
            f"UPDATE opportunities SET funding_max = 7000, funding_source = "
            f"'federal_default' WHERE {OFFICE}"
        ),
        *("amounts", "not_the_lowest_cap", "KY", "funding_max"),
    ),
    # freshness
    (
        f"UPDATE opportunities SET last_checked = '2026-12-27' WHERE {KY}",
        *("freshness", "too_old", "KY", "last_checked"),
    ),
    (
        f"UPDATE opportunities SET last_checked = '2027-01-05' WHERE {KY}",
        *("freshness", "in_the_future", "KY", "last_checked"),
    ),
    # drops: the wrong --input folder cannot say which pages changed
    (
        "UPDATE states SET last_checked = '2027-01-03' WHERE state_abb = 'KY'",
        *("drops", "not_built_from_input", "KY", None),
    ),
    # schema
    (
        f"UPDATE opportunities SET intake_type = '{SECRET}' WHERE title = '{TRAINING}'",
        *("schema", "not_in_list", "KY", "intake_type"),
    ),
    (
        f"UPDATE opportunities SET eligible_applicants = ['qio', NULL] WHERE {KY}",
        *("schema", "not_in_list", "KY", "eligible_applicants"),
    ),
    (
        f"UPDATE opportunities SET eligible_applicants = [] WHERE {KY}",
        *("schema", "blank", "KY", "eligible_applicants"),
    ),
    (
        "UPDATE opportunities SET extracted_by = NULL",
        *("schema", "missing", "KY", "extracted_by"),
    ),
    (
        f"UPDATE opportunities SET administering_agency = ' ' WHERE {KY}",
        *("schema", "blank", "KY", "administering_agency"),
    ),
    (
        "UPDATE opportunities SET first_seen = 'infinity'",
        *("schema", "impossible_date", "KY", "first_seen"),
    ),
    (
        "INSERT INTO requirements FROM requirements LIMIT 1",
        *("schema", "repeated_id", None, "requirement_id"),
    ),
    (
        (
            "UPDATE requirements SET opportunity_id = 'ffffffffffffffff' "
            "WHERE opportunity_id IS NOT NULL"
        ),
        *("schema", "no_such_grant", "KY", "opportunity_id"),
    ),
    (
        (
            "UPDATE requirements SET opportunity_id = (SELECT opportunity_id FROM "
            "opportunities WHERE state_abb = 'OH' LIMIT 1) WHERE state_abb = 'KY'"
        ),
        *("schema", "grant_of_other_state", "KY", "opportunity_id"),
    ),
    (
        f"UPDATE requirements SET scope = 'federal' WHERE {KY}",
        *("schema", "wrong_scope", "KY", "scope"),
    ),
    (
        "UPDATE states SET contact_verified = NULL",
        *("schema", "missing", "KY", "contact_verified"),
    ),
    # people
    *(
        (
            f"UPDATE {table} SET {column} = '{PERSON}' WHERE {where}",
            *("people", "person", state, column),
        )
        for table, column, where, state in (
            ("opportunities", "title", OFFICE, "KY"),
            ("opportunities", "administering_agency", OFFICE, "KY"),
            ("requirements", "requirement", KY, "KY"),
            ("requirements", "requirement", "state_abb = 'US'", "US"),
            ("requirements", "evidence_quote", KY, "KY"),
            ("states", "agency", KY, "KY"),
            ("federal_caps", "category", "category LIKE 'Example%'", "US"),
            ("evidence", "quote", "field = 'title'", "KY"),
        )
    ),
    *(
        (
            f"UPDATE {table} SET {column} = '{SECRET}' WHERE {where}",
            *("people", reason, state, column),
        )
        for table, column, where, reason, state in (
            ("opportunities", "state_name", KY, "not_a_state", "KY"),
            ("opportunities", "extracted_by", KY, "not_a_model", "KY"),
            ("opportunities", "source_url", KY, "not_a_registered_page", "KY"),
            ("opportunities", "application_contact", OFFICE, "not_an_office", "KY"),
            (
                "requirements",
                "requirement_id",
                f"kind = 'other' AND {KY}",
                "not_an_id",
                "KY",
            ),
            ("requirements", "source_url", KY, "not_a_registered_page", "KY"),
            ("states", "state_name", KY, "not_a_state", "KY"),
            ("states", "program_page_url", KY, "not_a_registered_page", "KY"),
            ("states", "contact_page_url", KY, "not_an_office", "KY"),
            ("federal_caps", "source_url", "true", "not_a_registered_page", "US"),
            ("evidence", "field", "field = 'title'", "not_a_field", "KY"),
            (
                "evidence",
                "source_url",
                "field = 'title'",
                "not_a_registered_page",
                "KY",
            ),
        )
    ),
    (
        # An agency is two unknown words without any sign next to them.
        f"UPDATE states SET agency = '{SECRET} Quagmire' WHERE {KY}",
        *("people", "person", "KY", "agency"),
    ),
    (
        f"UPDATE states SET contact_phone = '(217) 555-0100' WHERE {KY}",
        *("people", "not_an_office", "KY", "contact_phone"),
    ),
    (
        f"UPDATE requirements SET requirement = 'Call (217) 555-0100.' WHERE {KY}",
        *("people", "person", "KY", "requirement"),
    ),
    (
        (
            "UPDATE requirements SET requirement = 'Send it to "
            f"{SECRET.lower()}@health.example.gov.' WHERE {KY}"
        ),
        *("people", "person", "KY", "requirement"),
    ),
    (
        # An office mailbox that the state's own pages do not show.
        (
            "UPDATE requirements SET requirement = 'Send it to cmp@health.example.gov.' "
            f"WHERE {KY}"
        ),
        *("people", "person", "KY", "requirement"),
    ),
    (
        f"UPDATE opportunities SET application_method = NULL WHERE {OFFICE}",
        *("people", "not_an_office", "KY", "application_contact"),
    ),
    (
        (
            f"UPDATE evidence SET quote = '{SECRET} ' || quote "
            "WHERE field = 'contact_email'"
        ),
        *("people", "person_in_quote", None, "quote"),
    ),
    (
        (
            "UPDATE evidence SET quote = 'send the form' "
            "WHERE field = 'application_contact'"
        ),
        *("people", "quote_without_value", "KY", "quote"),
    ),
    (
        # Without a grant there is no value to compare it with.
        "UPDATE evidence SET opportunity_id = NULL WHERE field = 'application_contact'",
        *("people", "quote_without_value", None, "quote"),
    ),
    (
        (
            "UPDATE evidence SET source_url = 'https://other.example.gov' "
            "WHERE field = 'contact_email'"
        ),
        *("people", "unknown_state", None, "source_url"),
    ),
]


@pytest.mark.parametrize(("sql", "check", "reason", "state", "column"), BROKEN)
def test_one_broken_value_blocks(first, sql, check, reason, state, column):
    first.edit(sql)
    place = {"column": column} | ({"state": state} if state else {})
    first.blocked(check, reason, **place)


def test_problem_names_the_grant(first):
    first.edit(f"UPDATE opportunities SET status = 'closed' WHERE {OFFICE}")
    grants = read_release(first.release).grants.values()
    wanted = {g["opportunity_id"] for g in grants if g["title"] == COMFORT}
    found = {(p["id"], p["table"]) for p in first.judge()["problems"]}
    assert len(found) == 1
    assert found <= {(key, "opportunities") for key in wanted}


# coverage


def test_state_twice_or_unknown_blocks(first):
    first.edit(
        "INSERT INTO states FROM states WHERE state_abb = 'WY'",
        "INSERT INTO states SELECT * REPLACE ('ZZ' AS state_abb) FROM states "
        "WHERE state_abb = 'WY'",
    )
    found = [p for p in first.judge()["problems"] if p["check"] == "coverage"]
    assert [(p["reason"], p["state"]) for p in found] == [
        ("repeated", "WY"),
        ("unknown_state", None),
    ]


# schema


def problems(world: World, check: str) -> list[tuple]:
    found = [p for p in world.judge()["problems"] if p["check"] == check]
    return [(p["reason"], p["table"], p["column"]) for p in found]


@pytest.mark.parametrize(
    ("sql", "wanted"),
    [
        (
            "ALTER TABLE states DROP COLUMN agency",
            ("wrong_column", "states", "agency"),
        ),
        (
            # The only way to store NaN.
            "ALTER TABLE opportunities ALTER funding_max TYPE DOUBLE USING 'nan'",
            ("wrong_column", "opportunities", "funding_max"),
        ),
        (
            f"ALTER TABLE states ADD COLUMN {SECRET} VARCHAR",
            ("unknown_column_or_order", "states", None),
        ),
        ("DELETE FROM opportunities", ("empty_table", "opportunities", None)),
        ("DELETE FROM requirements", ("empty_table", "requirements", None)),
        ("DELETE FROM evidence", ("empty_table", "evidence", None)),
        ("DELETE FROM states", ("empty_table", "states", None)),
    ],
)
def test_wrong_columns_and_empty_tables_block(first, sql, wanted):
    first.edit(sql)
    assert wanted in problems(first, "schema")


@pytest.mark.parametrize(
    ("sql", "check", "reason", "column"),
    [
        (
            "UPDATE states SET opportunity_count = 3 WHERE state_abb = 'KY'",
            *("schema", "wrong_count", "opportunity_count"),
        ),
        (
            "UPDATE states SET open_count = 2 WHERE state_abb = 'KY'",
            *("schema", "wrong_count", "open_count"),
        ),
        (
            "UPDATE states SET has_public_page = false WHERE state_abb = 'KY'",
            *("schema", "contradiction", "has_public_page"),
        ),
        (
            "UPDATE states SET program_page_url = NULL WHERE state_abb = 'KY'",
            *("schema", "contradiction", "program_page_url"),
        ),
        (
            f"UPDATE requirements SET state_abb = 'VT' WHERE {KY} AND kind = 'other'",
            *("schema", "data_without_page", None),
        ),
        (
            f"UPDATE opportunities SET last_checked = '2027-01-03' WHERE {KY}",
            *("freshness", "not_the_day_of_its_state", "last_checked"),
        ),
        (
            "UPDATE federal_caps SET max_duration_months = -1",
            *("amounts", "negative", "max_duration_months"),
        ),
        (
            "UPDATE evidence SET field = 'status' WHERE field = 'title'",
            *("people", "not_a_field", "field"),
        ),
    ],
)
def test_values_that_must_agree_block(first, sql, check, reason, column):
    first.edit(sql, count=False)
    found = [p for p in first.judge()["problems"] if p["check"] == check]
    assert (reason, column) in {(p["reason"], p["column"]) for p in found}


@pytest.mark.parametrize("table", KEYS)
def test_csv_with_other_rows_blocks(first, table):
    path = first.release / f"{table}.csv"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    path.write_text("".join(lines[:-1]), encoding="utf-8")
    first.blocked("schema", "csv_differs", table=table)


def test_file_the_gate_does_not_read_blocks(first):
    (first.release / f"{SECRET}.txt").write_text(PERSON)
    first.blocked("schema", "unexpected_file")


@pytest.mark.parametrize("name", ["changes.csv", "feed.xml"])
def test_change_file_without_a_change_blocks(second, name):
    shutil.copyfile(second.previous / name, second.release / name)
    assert ("differs_from_tables", name, None) in problems(second, "schema")


def test_release_built_for_another_day_blocks(first):
    build(first.input, first.release, date(2027, 1, 3), None)
    assert ("differs_from_tables", "feed.xml", None) in problems(first, "schema")


# evidence and amounts


NO_MAXIMUM = "DELETE FROM evidence WHERE field = 'funding_max' AND quote LIKE '%$50,%'"


@pytest.mark.parametrize(("value", "passes"), [(5000, True), (9000, False)])
def test_federal_default_is_the_lowest_cap_and_needs_no_quote(first, value, passes):
    first.edit(
        f"UPDATE opportunities SET funding_max = {value}, "
        f"funding_source = 'federal_default' WHERE title = '{COMFORT}'",
        NO_MAXIMUM,
    )
    if passes:
        assert first.judge()["passed"]
    else:
        first.blocked("amounts", "not_the_lowest_cap", column="funding_max")


@pytest.mark.parametrize("source", ["state_stated", "federal_default"])
def test_minimum_of_zero_follows_the_rule_of_extraction(first, source):
    """The quote states $1,000 as the minimum."""
    statements = [f"UPDATE opportunities SET funding_min = 0 WHERE {OFFICE}"]
    if source == "federal_default":
        statements += [
            (
                "UPDATE opportunities SET funding_max = 5000, "
                f"funding_source = 'federal_default' WHERE title = '{COMFORT}'"
            ),
            NO_MAXIMUM,
        ]
    first.edit(*statements)
    first.blocked("evidence", "no_quote", state="KY", column="funding_min")


def test_minimum_of_zero_beside_a_federal_default(first):
    """Extraction accepted it when there was no maximum yet."""
    first.edit(
        "UPDATE opportunities SET funding_min = 0, funding_max = 5000, "
        f"funding_source = 'federal_default' WHERE title = '{COMFORT}'",
        NO_MAXIMUM,
        "UPDATE evidence SET quote = 'from $0' "
        "WHERE field = 'funding_min' AND quote LIKE '%$50,%'",
    )
    assert first.judge()["passed"]


def test_dates_are_worked_out_again(first):
    """Yearless quotes give derived dates; a reversed range is kept as stated."""
    first.edit(
        "UPDATE evidence SET quote = 'accepted from January 4 to March 31' "
        "WHERE field = 'open_date'",
        "UPDATE opportunities SET open_date_basis = 'derived', "
        f"close_date_basis = 'derived' WHERE title = '{COMFORT}'",
    )
    assert first.judge()["passed"]
    first.edit("UPDATE evidence SET quote = 'accepted' WHERE field = 'open_date'")
    first.blocked("evidence", "not_from_quotes", state="KY", column="close_date")


def test_closing_before_the_opening_blocks(first):
    first.edit(
        "UPDATE evidence SET quote = 'accepted from March 31, 2027 to January 4, 2027' "
        "WHERE field = 'open_date'",
        "UPDATE opportunities SET open_date = '2027-03-31', close_date = '2027-01-04', "
        f"status = 'upcoming' WHERE title = '{COMFORT}'",
    )
    first.blocked("dates", "closes_before_it_opens", state="KY", column="close_date")


@pytest.mark.parametrize(
    ("field", "table"),
    [
        ("application_contact", "opportunities"),
        ("contact_email", "states"),
        ("mailing_address", "states"),
    ],
)
def test_contact_without_its_quote_blocks(first, field, table):
    first.edit(f"DELETE FROM evidence WHERE field = '{field}'")
    first.blocked("evidence", "no_quote", state="KY", table=table, column=field)


def test_contact_quote_of_another_page_blocks(first):
    first.reads("KY", {url("KY"): MAIN, "https://ky.example.gov/other": MAIN})
    first.edit(
        "UPDATE states SET contact_source_url = 'https://ky.example.gov/other' "
        f"WHERE {KY}"
    )
    found = {(p["check"], p["reason"]) for p in first.judge()["problems"]}
    assert ("evidence", "no_quote") in found


def test_other_office_contact_than_the_quoted_one_blocks(first):
    first.edit(
        "UPDATE opportunities SET application_contact = 'cmp@health.example.gov' "
        f"WHERE {OFFICE}"
    )
    assert ("no_quote", "opportunities", "application_contact") in problems(
        first, "evidence"
    )


def test_quote_of_another_grant_does_not_count(first):
    first.edit(
        "UPDATE evidence SET opportunity_id = (SELECT opportunity_id FROM "
        f"opportunities WHERE title = '{TRAINING}' AND state_abb = 'KY') "
        f"WHERE field = 'open_date' AND source_url = '{url('KY')}'",
    )
    first.blocked("evidence", "not_from_quotes", state="KY", column="open_date")


def test_amount_above_the_lowest_cap_without_a_quote_blocks_twice(first):
    first.edit("DELETE FROM evidence WHERE field IN ('funding_max', 'funding_min')")
    grants = [
        (p["check"], p["reason"], p["column"])
        for p in first.judge()["problems"]
        if p["state"] == "KY"
    ]
    # $4,000 is below the cap of $5,000, so only `evidence` blocks it.
    assert grants.count(("amounts", "above_federal_cap", "funding_max")) == 1
    assert grants.count(("evidence", "no_quote", "funding_max")) == 2


@pytest.mark.parametrize(
    ("value", "reason"), [(60000, "minimum_above_maximum"), (-1, "negative")]
)
def test_impossible_minimum_blocks(first, value, reason):
    first.edit(f"UPDATE opportunities SET funding_min = {value} WHERE {OFFICE}")
    assert (reason, "opportunities", "funding_min") in problems(first, "amounts")


# drops


def drop_a_grant(world: World) -> None:
    owner = (
        f"(SELECT opportunity_id FROM opportunities WHERE state_abb = 'OH' "
        f"AND title = '{TRAINING}')"
    )
    world.edit(
        f"DELETE FROM evidence WHERE opportunity_id = {owner}",
        f"DELETE FROM opportunities WHERE opportunity_id = {owner}",
    )


def test_fewer_grants_on_the_same_pages_blocks(second):
    drop_a_grant(second)
    second.blocked("drops", "fewer_grants_same_pages", state="OH")


def test_fewer_grants_on_a_changed_page_warns(second):
    drop_a_grant(second)
    second.reads("OH", {url("OH"): MAIN + "More."})
    result = second.judge()
    assert result["passed"]
    assert ("fewer_grants", "OH") in {
        (w["reason"], w["state"]) for w in result["warnings"]
    }


OTHER = "https://oh.example.gov/other"


@pytest.mark.parametrize("pages", [{OTHER: MAIN}, {url("OH"): MAIN, OTHER: MAIN}])
def test_same_text_elsewhere_or_twice_is_no_change(second, pages):
    drop_a_grant(second)
    second.reads("OH", pages)
    # The rows still name the old address.
    second.edit_json(
        second.input / "OH.json", lambda r: r.update(program_page_url=url("OH"))
    )
    second.blocked("drops", "fewer_grants_same_pages", state="OH")


def test_one_more_page_with_a_new_text_warns(second):
    drop_a_grant(second)
    second.reads("OH", {url("OH"): MAIN, OTHER: "A budget is required."})
    assert second.judge()["passed"]


@pytest.mark.parametrize("folder", ["input", "old_input"])
@pytest.mark.parametrize("pages", [None, {}])
def test_fewer_grants_without_page_hashes_blocks(second, folder, pages):
    drop_a_grant(second)

    def forget(record: dict) -> None:
        if pages is None:
            record.pop("extracted_from")
        else:
            record["extracted_from"]["pages"] = pages

    second.edit_json(getattr(second, folder) / "OH.json", forget)
    second.blocked("drops", "cannot_compare_pages", state="OH")


def test_no_page_hashes_block_without_a_loss_too(first):
    first.edit_json(
        first.input / "OH.json", lambda r: r["extracted_from"].update(pages={})
    )
    first.blocked("drops", "cannot_compare_pages", state="OH", table="states")


def test_page_hashes_that_are_not_those_of_the_store_block(second):
    drop_a_grant(second)
    second.edit_json(
        second.input / "OH.json",
        lambda r: r["extracted_from"]["pages"].update({url("OH"): "f" * 64}),
    )
    second.blocked("drops", "not_read_from_store", state="OH")


def test_federal_rules_without_a_federal_file_block(first):
    (first.input / "US.json").unlink()
    first.blocked("drops", "not_built_from_input", state="US")


def test_fewer_grants_with_input_of_another_release_blocks(second):
    drop_a_grant(second)
    second.reads("OH", {url("OH"): MAIN + "More."})
    second.edit_json(
        second.old_input / "OH.json", lambda r: r.update(last_checked="2026-12-28")
    )
    second.blocked("drops", "cannot_compare_pages", state="OH")


@pytest.mark.parametrize("title", [None, PERSON])
def test_state_that_lost_its_page_warns(second, title, monkeypatch):
    """Otherwise no later release could ever pass. The real prune and build run."""
    if title:
        second.change_previous(
            f"UPDATE opportunities SET title = '{PERSON}' WHERE state_abb = 'OH' "
            f"AND title = '{COMFORT}'"
        )
    old = REGISTRY["OH"]
    gone = Entry("OH", (), old.checked, "", old.state_name, False)
    monkeypatch.setitem(REGISTRY, "OH", gone)
    Store(second.store).prune([gone])
    second.extracted({"KY": small_answer()}, only=["OH"])
    second.built()
    if title:
        second.blocked("people", "person", state="OH", column="title")
        return
    result = second.judge()
    assert result["problems"] == []
    reasons = {w["reason"] for w in result["warnings"] if w["state"] == "OH"}
    assert reasons == {"fewer_grants", "fewer_rules"}


# freshness


@pytest.mark.parametrize(
    ("day", "passes"), [("2026-12-28", True), ("2026-12-27", False)]
)
def test_seven_days_are_allowed(first, day, passes):
    for name in ("KY", "OH"):
        path = first.input / f"{name}.json"
        first.edit_json(path, lambda record: record.update(last_checked=day))
    for table in ("states", "opportunities"):
        first.edit(
            f"UPDATE {table} SET last_checked = '{day}' WHERE state_abb IN ('KY', 'OH')"
        )
    if passes:
        assert first.judge()["passed"]
    else:
        first.blocked("freshness", "too_old", table="states", state="KY")


def test_never_checked_blocks_unless_failed(first):
    first.edit("UPDATE states SET last_checked = NULL WHERE state_abb = 'KY'")
    assert ("missing", "states", "last_checked") in problems(first, "freshness")


# people


def test_every_text_column_is_known():
    """Fails when the dictionary gets a text column that `people` does not know."""
    found = {
        table: {
            name
            for name, column in columns.items()
            if column.kind.startswith("VARCHAR") and not column.values
        }
        for table, columns in load_columns().items()
    }
    assert found == {table: set(kinds) for table, kinds in gate.TEXT_COLUMNS.items()}


@pytest.mark.parametrize("kind", ["VARCHAR", "VARCHAR[]"])
def test_new_text_column_in_the_dictionary_blocks(first, monkeypatch, kind):
    schema = load_columns()
    column = schema["states"]["agency"]._replace(kind=kind)
    schema["states"]["remarks"] = column
    monkeypatch.setattr(gate, "load_columns", lambda: schema)
    first.edit(f"ALTER TABLE states ADD COLUMN remarks {kind}")
    assert ("unknown_text_column", "states", "remarks") in problems(first, "people")


def test_kept_state_is_read_too(second):
    second.edit(
        f"UPDATE requirements SET requirement = '{PERSON}' WHERE state_abb = 'TN'"
    )
    second.blocked("people", "person", state="TN", column="requirement")


def test_state_without_page_text_blocks(first):
    record = Store(first.store).records["KY", url("KY")]
    store = Store(first.store)
    store.path("KY", url("KY")).unlink()
    del store.records["KY", url("KY")]
    store._save_index()
    assert record.last_ok
    first.blocked("people", "no_page_text", table="states", column="agency")
    first.blocked("people", "no_page_text", table="evidence", column="quote")


def test_unknown_state_of_a_rule_blocks(first):
    first.edit(
        f"UPDATE requirements SET state_abb = 'ZZ' WHERE {KY} AND kind = 'other'"
    )
    first.blocked("people", "not_a_state", state=None, column="state_abb")


def test_old_title_with_a_person_blocks(second):
    second.change_previous(
        f"UPDATE opportunities SET title = '{PERSON}' WHERE {OFFICE}"
    )
    second.blocked("people", "person", table="changes.csv", column="old_value")


@pytest.mark.parametrize(
    ("column", "value", "reason", "table", "place"),
    [
        ("title", PERSON, "person", "changes.csv", "title"),
        ("opportunity_id", SECRET, "not_an_id", "changes.csv", "opportunity_id"),
        (
            "source_url",
            f"https://ky.example.gov/{SECRET}@example.com",
            *("person_or_unknown_text", "feed.xml", "href"),
        ),
        (
            "source_url",
            "https://ky.example.gov/217-555-0100",
            *("person_or_unknown_text", "feed.xml", "href"),
        ),
    ],
)
def test_removed_grant_with_a_person_blocks(
    second, column, value, reason, table, place
):
    values = {"opportunity_id": "e" * 16, "title": "Old Grant"} | {column: value}
    new = ", ".join(f"'{v}' AS {name}" for name, v in values.items())
    second.change_previous(
        f"INSERT INTO opportunities SELECT * REPLACE ({new}) FROM opportunities "
        f"WHERE {OFFICE}"
    )
    if column == "source_url":  # even a page that was registered
        second.edit_json(
            second.old_input / "KY.json",
            lambda r: r["extracted_from"]["pages"].update({value: "f" * 64}),
        )
    second.blocked("people", reason, table=table, column=place)


@pytest.mark.parametrize(
    ("cells", "reason", "column"),
    [
        ({"release_date": SECRET}, "another_day", "release_date"),
        ({"change": SECRET}, "not_in_list", "change"),
        ({"field": "status", "old_value": SECRET}, "not_in_list", "old_value"),
        ({"field": "funding_max", "old_value": SECRET}, "unreadable", "old_value"),
        ({"field": "open_date", "new_value": SECRET}, "unreadable", "new_value"),
        (
            {"field": "application_contact", "old_value": MAILBOX},
            *("old_contact", "old_value"),
        ),
        (
            {"field": "application_contact", "new_value": SECRET},
            *("not_an_office", "new_value"),
        ),
    ],
)
def test_every_cell_of_a_change_is_read(second, monkeypatch, cells, reason, column):
    """As if `find_changes` had learned to write it."""

    def changes(*args):
        found = find_changes(*args)
        empty = {"old_value": "", "new_value": ""}
        index = next(i for i, c in enumerate(found) if c.field == "funding_max")
        found[index] = found[index]._replace(**empty | cells)
        return found

    monkeypatch.setattr(gate, "find_changes", changes)
    assert (reason, "changes.csv", column) in problems(second, "people")


def test_new_column_of_the_change_files_blocks(second, monkeypatch):
    for name in ("title", "field"):
        kinds = {k: v for k, v in gate.CHANGE_COLUMNS.items() if k != name}
        with monkeypatch.context() as patch:
            patch.setattr(gate, "CHANGE_COLUMNS", kinds)
            second.blocked("people", "unknown_text_column", column=name)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("<updated>", f"<note>{SECRET}</note><updated>"),
        ("<entry>", f'<entry by="{SECRET}">'),
        ("<name>CMPRP open dataset", f"<name>{SECRET}"),
    ],
)
def test_new_text_of_the_feed_blocks(second, monkeypatch, old, new):
    """As if `to_feed` had learned to write it."""

    def feed(*args):
        return to_feed(*args).replace(old, new)

    monkeypatch.setattr(gate, "to_feed", feed)
    path = second.release / "feed.xml"
    path.write_text(path.read_text("utf-8").replace(old, new), encoding="utf-8")
    second.blocked("people", "person_or_unknown_text", table="feed.xml")


REGISTERED = "https://ky.example.gov/"


@pytest.mark.parametrize("before", ["", "call", "call-", "tel_", "x/", "2-"])
@pytest.mark.parametrize(
    "gap", ["-", "--", ".", "_", "/", "%20", " - ", ")-(", "~~~~~"]
)
@pytest.mark.parametrize("after", ["", "x", ".pdf", "/a", "-2"])
def test_every_separator_in_a_phone_number_is_seen(before, gap, after):
    for groups in (["555", "0100"], ["217", "555", "0100"], ["217", "5550100"]):
        assert code_shows_contact(f"{REGISTERED}{before}{gap.join(groups)}{after}")
        if len(groups[1]) != 4:
            groups = ["1", *groups]
            assert code_shows_contact(f"{REGISTERED}{before}{gap.join(groups)}{after}")
    assert code_shows_contact(f"{REGISTERED}{before}1{gap}2175550100{after}")
    for number in (
        "1217{}5550100",
        "1217555{}0100",
        "1217{}555{}0100",
        "1{}217555{}0100",
    ):
        for plus in ("", "+", "%2B", "+ "):
            written = number.replace("{}", gap)
            assert code_shows_contact(f"{REGISTERED}{before}{plus}{written}{after}")
    assert code_shows_contact(f"{REGISTERED}{before}+12175550100{after}")
    for number in ("2+12175550100", "2%2B12175550100", "call+123-4567"):
        assert code_shows_contact(f"{REGISTERED}{before}{number}{after}")


@pytest.mark.parametrize(
    ("value", "shows"),
    [
        *(
            (f"{REGISTERED}{SECRET}@example.com", True),
            (f"{REGISTERED}a%40b.com", True),
        ),
        *((f"{REGISTERED}call555-0100", True), ("example/x555-0100", True)),
        *((f"{REGISTERED}call1-2175550100", True), (f"{REGISTERED}a555--0100", True)),
        *((f"{REGISTERED}a%2540b.com", True), (f"{REGISTERED}217-555-0100", True)),
        *((f"{REGISTERED}(217)5550100", True), (f"{REGISTERED}%2B12175550100", True)),
        *((f"{REGISTERED}1-2175550100", True), (f"{REGISTERED}call-555-0100", True)),
        *(
            (f"{REGISTERED}form_03122018.pdf", False),
            (f"{REGISTERED}2175550100", False),
        ),
        *(
            (f"{REGISTERED}HFC-31607-27502.pdf", False),
            (f"{REGISTERED}03.20.2025", False),
        ),
        *(("example/model-4.1-2025-04-14", False), ("example/model-20250514", False)),
        *(("example/217-555-0100", True), ("example/+12175550100", True)),
    ],
)
def test_contact_in_a_url_or_model_name(first, value, shows):
    assert code_shows_contact(value) == shows
    if value.startswith(REGISTERED):
        first.reads("KY", {url("KY"): MAIN, value: "A budget is required."})
        first.edit(f"UPDATE requirements SET source_url = '{value}' WHERE {KY}")
        column = "source_url"
    else:
        first.edit(f"UPDATE opportunities SET extracted_by = '{value}' WHERE {KY}")
        column = "extracted_by"
    if shows:
        first.blocked("people", "person", state="KY", column=column)
    else:
        assert first.judge()["passed"]


@pytest.mark.parametrize("name", ["changes.csv", "feed.xml"])
def test_person_only_in_a_change_file_blocks(second, name):
    path = second.release / name
    text = path.read_text(encoding="utf-8")
    assert "Resident Care Grant" in text
    path.write_text(text.replace("Resident Care Grant", PERSON), encoding="utf-8")
    assert ("text_not_from_tables", name, None) in problems(second, "people")


# eval


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda r: r["states"].pop("KY"), "no_answer"),
        (lambda r: r["states"]["KY"].update(missing_prediction=True), "no_answer"),
        (lambda r: r["states"]["KY"].update(invalid_prediction=True), "no_answer"),
        (lambda r: r["states"].update(ZZ={}), "incomplete_report"),
        (lambda r: r.update(scorer_version="0"), "incomplete_report"),
        (lambda r: r["overall"].update(score=None), "incomplete_report"),
        (lambda r: r["overall"].update(score=True), "incomplete_report"),
        (lambda r: r["overall"].update(score=1.1), "incomplete_report"),
        (lambda r: r["overall"].update(score=0.5), "incomplete_report"),
        (lambda r: r.pop("fields"), "incomplete_report"),
        (lambda r: r.update(fields={}), "incomplete_report"),
        (lambda r: r["fields"].pop("title"), "incomplete_report"),
        # Not written for every answer, so only the sums show that it is gone.
        (lambda r: r["fields"].pop("evidence_links"), "incomplete_report"),
        (lambda r: r["fields"]["title"].update(score=None), "incomplete_report"),
        (lambda r: r["fields"]["title"].pop("slots"), "incomplete_report"),
        (
            lambda r: r["fields"]["evidence_links"].update(score="1"),
            "incomplete_report",
        ),
        (lambda r: r["states"]["KY"].update(score=None), "incomplete_report"),
        (lambda r: r["states"]["KY"].update(score=0.1), "incomplete_report"),
        (lambda r: r["states"]["KY"].pop("wrong"), "incomplete_report"),
        (lambda r: r["overall"].pop("missing"), "incomplete_report"),
    ],
)
def test_bad_report_blocks(first, change, reason):
    first.edit_json(first.report, change)
    first.blocked("eval", reason)


@pytest.mark.parametrize("kept", [0, 1])
def test_state_that_was_not_scored_blocks(first, kept):
    """The totals agree, so only the state's own count shows it."""

    def unscore(report: dict) -> None:
        parts = (*report["states"].values(), *report["fields"].values())
        for part in (*parts, report["overall"]):
            part["score"] = 1  # so every mean stays the same
        entry = report["states"]["KY"]
        gone = entry["fields"] - kept
        entry["fields"] = kept
        report["overall"]["fields"] -= gone
        field = max(report["fields"].values(), key=lambda one: one["slots"])
        assert field["slots"] > gone
        field["slots"] -= gone

    first.edit_json(first.report, unscore)
    first.blocked("eval", "incomplete_report")


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda b: b["fixtures"].pop(), "baseline_of_other_answers"),
        (lambda b: b.update(scorer_version="0"), "baseline_of_other_answers"),
        (lambda b: b.update(overall=None), "baseline_of_other_answers"),
        (lambda b: b["states"].pop("KY"), "baseline_of_other_answers"),
        (lambda b: b["states"].update(KY=None), "baseline_of_other_answers"),
        (lambda b: b.pop("overall"), "crashed:KeyError"),
        (lambda b: b.update(overall=b["overall"] + 0.0001), "below_baseline"),
    ],
)
def test_bad_baseline_blocks(first, change, reason):
    first.edit_json(first.fixtures / "baseline.json", change)
    first.blocked("eval", reason)


def test_no_baseline_blocks(first):
    (first.fixtures / "baseline.json").unlink()
    first.blocked("eval", "no_baseline")


# All at once, crashes and files


def test_all_problems_are_reported_together(first, capsys):
    first.edit(
        "DELETE FROM states WHERE state_abb = 'WY'",
        f"UPDATE opportunities SET title = '{PERSON}' WHERE {OFFICE}",
        f"UPDATE opportunities SET intake_type = '{SECRET}' WHERE title = '{TRAINING}'",
        "UPDATE opportunities SET status = 'closed', last_checked = '2026-01-01'",
        "DELETE FROM evidence WHERE field = 'open_date'",
        "DELETE FROM federal_caps",
    )
    first.edit_json(
        first.input / "KY.json",
        lambda r: r.update(last_checked=None, fetch_status="failed"),
    )
    (first.fixtures / "baseline.json").unlink()
    assert cli.main(first.args()) == 1
    out, err = capsys.readouterr()
    assert SECRET not in out + err
    assert {p["check"] for p in json.loads(out)["problems"]} == set(gate.CHECKS)


@pytest.mark.parametrize("name", gate.CHECKS)
def test_crash_in_a_check_blocks_and_keeps_what_was_found(first, monkeypatch, name):
    def crash(_release):
        yield gate.Problem("before")
        raise RuntimeError(SECRET)

    monkeypatch.setitem(gate.CHECKS, name, crash)
    found = first.judge()["problems"]
    assert [(p["check"], p["reason"]) for p in found] == [
        (name, "before"),
        (name, "crashed:RuntimeError"),
    ]


def test_crash_in_the_warnings_blocks(first, monkeypatch):
    monkeypatch.setattr(gate, "_warnings", lambda _release: 1 / 0)
    first.blocked("warnings", "crashed:ZeroDivisionError")


def test_flagged_grant_and_fewer_rules_warn(second):
    second.edit(
        f"UPDATE opportunities SET review_status = 'flagged' WHERE title = '{TRAINING}'",
        "DELETE FROM requirements WHERE state_abb = 'OH' AND kind = 'other'",
    )
    result = second.judge()
    assert result["passed"]
    found = {(w["reason"], w["state"]) for w in result["warnings"]}
    assert {("flagged", "KY"), ("flagged", "OH"), ("fewer_rules", "OH")} <= found


RELEASE_FILES = [f"{t}.{x}" for t in KEYS for x in ("parquet", "csv")]


@pytest.mark.parametrize(
    "path",
    [
        *(f"release/{name}" for name in (*RELEASE_FILES, "changes.csv", "feed.xml")),
        *("store/fetch.json", "store/pages", "report.json", "in", "old-in"),
        *("old-release/opportunities.parquet", "old-release/evidence.parquet"),
    ],
)
def test_missing_file_is_exit_code_2(second, capsys, path):
    target = second.root / path
    shutil.rmtree(target) if target.is_dir() else target.unlink()
    assert cli.main(second.args()) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert set(json.loads(err)) == {"error", "file"}
    assert not target.exists()


@pytest.mark.parametrize(
    "path",
    [
        *("release/states.parquet", "store/fetch.json", "report.json", "in/KY.json"),
        *("old-in/KY.json", "old-release/states.parquet"),
    ],
)
def test_damaged_file_is_exit_code_2(second, capsys, path):
    (second.root / path).write_text(f'{{"{SECRET}": NaN')
    assert cli.main(second.args()) == 2
    out, err = capsys.readouterr()
    assert out == "" and "error" in json.loads(err)
    assert SECRET not in err


def test_damaged_page_text_is_exit_code_2(first, capsys):
    Store(first.store).path("KY", url("KY")).write_text(SECRET)
    assert cli.main(first.args()) == 2
    assert SECRET not in capsys.readouterr().err


def test_unexpected_error_while_reading_is_exit_code_2(first, monkeypatch, capsys):
    def crash(*_args):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(gate, "load", crash)
    assert cli.main(first.args()) == 2
    assert json.loads(capsys.readouterr().err) == {
        "error": "crashed",
        "problem": "RuntimeError",
    }


@pytest.mark.parametrize("option", ["--previous", "--previous-input"])
def test_previous_folders_come_together(first, capsys, option):
    with pytest.raises(SystemExit) as stopped:
        cli.main([*first.args(), option, "folder"])
    assert stopped.value.code == 2
    assert "come together" in capsys.readouterr().err


# The real pages


def test_expected_answers_of_the_saved_states_are_no_false_block(first, monkeypatch):
    """Their expected answers, through the check, the build and the gate."""
    saved = {state: _saved_pages(STATES / state) for state in ALL_STATES}
    registry = dict(REGISTRY)
    store = Store(first.store)
    for state, pages in saved.items():
        urls = tuple(page.url for page in pages)
        old = registry[state]
        registry[state] = Entry(
            *(state, urls, old.checked, "", old.state_name, True, urls[0])
        )
        store.prune([registry[state]])
        for saved_page in pages:
            digest = sha256(saved_page.text.encode()).hexdigest()
            record = Record(
                *(state, saved_page.url), result="ok", last_ok=WEEK1, sha256=digest
            )
            store.save(record, saved_page.text)
    monkeypatch.setitem(globals(), "REGISTRY", registry)
    monkeypatch.setitem(globals(), "url", lambda s: registry[s].program_page_url or CMS)
    for state in ALL_STATES:
        (first.input / f"{state}.json").unlink()
    first.extracted({state: without_lost_rules(state) for state in ALL_STATES})
    shutil.rmtree(first.release)
    first.built()
    release = read_release(first.release)
    kept = {row["state_abb"] for row in release.rules.values()} & {*ALL_STATES}
    assert len(kept) >= 6 and len(release.grants) >= 8
    found = [
        tuple(p[key] for key in ("check", "reason", "table", "state", "column"))
        for p in first.judge()["problems"]
    ]
    assert found == []
