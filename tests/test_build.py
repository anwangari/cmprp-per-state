"""Build stage: state files in, table and change files out. All data is synthetic."""

import copy
import csv
import hashlib
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

import cmprp.build as build_module
from cmprp.cli import main
from cmprp.schema import create_tables

TABLES = ["opportunities", "requirements", "states", "federal_caps", "evidence"]
TABLE_FILES = [f"{t}.{ext}" for t in TABLES for ext in ("csv", "parquet")]
FILES = sorted([*TABLE_FILES, "changes.csv", "feed.xml"])
CONTACTS = ("contact_email", "contact_phone", "mailing_address", "contact_page_url")
MODEL = "example/model-1"
STATES = Path(__file__).parent / "fixtures" / "states"


def opportunity(title="Example Grant", **over):
    row = {
        "title": title,
        "administering_agency": "Example Agency",
        "eligible_applicants": ["nursing_facility", "nonprofit"],
        "intake_type": "rolling",
        "funding_min": 0,
        "funding_max": 50000,
        "funding_basis": "project",
        "application_method": "email",
        "application_contact": "grants@example.org",
    }
    return row | over


def rule(
    text="Include a budget.",
    kind="budget_rule",
    quote="a budget is required",
    grants=(),
):
    return {
        "kind": kind,
        "requirement": text,
        "evidence_quote": quote,
        "opportunity_indexes": list(grants),
    }


def quote(field="funding_max", text="up to $50,000", grants=()):
    return {"field": field, "quote": text, "opportunity_indexes": list(grants)}


def page(n=1, opps=(), rules=(), quotes=(), caps=(), verified=None, **state):
    return {
        "source_url": f"https://example.org/page{n}",
        "extracted_by": MODEL,
        "extraction": {
            "opportunities": list(opps),
            "requirements": list(rules),
            "state": dict.fromkeys(("agency", *CONTACTS)) | state,
            "evidence": list(quotes),
            "federal_caps": list(caps),
        },
        "quote_verified": verified,
    }


def state(*pages, abb="KY", **over):
    record = {
        "state_abb": abb,
        "state_name": f"State {abb}",
        "has_public_page": True,
        "program_page_url": "https://example.org/program",
        "fetch_status": "ok",
        "last_checked": "2026-01-05",
        "contact_verified": None,
        "pages": list(pages),
    }
    return record | over


def cap(category="Example category", **over):
    row = {
        "category": category,
        "cap_per_facility_per_year": 5000,
        "multi_year_max": None,
        "max_duration_months": 36,
    }
    return row | over


def federal(*pages):
    return {"state_abb": "US", "pages": list(pages)}


class Runner:
    def __init__(self, root: Path, capsys) -> None:
        self.input = root / "in"
        self.output = root / "work" / "out"
        self.capsys = capsys
        self.release = "2026-01-05"
        self.previous: Path | None = None

    def write(self, *records) -> None:
        self.input.mkdir(exist_ok=True)
        for record in records:
            path = self.input / f"{record['state_abb']}.json"
            path.write_text(json.dumps(record), encoding="utf-8")

    def run(self) -> tuple[int, str, str]:
        paths = ["--input", str(self.input), "--output", str(self.output)]
        last = ["--previous", str(self.previous)] if self.previous else []
        last = last or ["--first-release"]
        code = main(["build", *paths, "--release-date", self.release, *last])
        captured = self.capsys.readouterr()
        return code, captured.out, captured.err

    def ok(self, *records) -> dict:
        self.write(*records)
        code, out, err = self.run()
        assert (code, err) == (0, "")
        return json.loads(out)

    def fails(self, *records) -> dict:
        self.write(*records)
        code, out, err = self.run()
        assert (code, out) == (1, "")
        assert not self.output.exists()
        assert err.count("\n") == 1
        error = json.loads(err)
        assert set(error) == {"error", "file", "location"}
        return error

    def next_release(self, day: str) -> None:
        """Later builds compare with the output of the last one."""
        self.previous = self.output
        self.output = self.output.with_name(f"out-{day}")
        self.release = day

    def rows(self, table: str) -> list[dict]:
        rel = duckdb.connect().read_parquet(str(self.output / f"{table}.parquet"))
        return [dict(zip(rel.columns, r, strict=True)) for r in rel.fetchall()]

    def csv(self, table: str) -> list[dict]:
        with (self.output / f"{table}.csv").open(encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))


@pytest.fixture
def runner(tmp_path, capsys) -> Runner:
    return Runner(tmp_path, capsys)


def sha16(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:16]


# Rows


def test_one_states_row_per_state_file_and_none_for_us(runner):
    runner.ok(
        state(page(opps=[opportunity()])),
        state(page(), abb="TN"),
        federal(page(caps=[cap()], rules=[rule()])),
    )
    rows = runner.rows("states")
    assert [(r["state_abb"], r["opportunity_count"]) for r in rows] == [
        ("KY", 1),
        ("TN", 0),
    ]
    assert rows[0]["state_name"] == "State KY"
    assert rows[0]["has_public_page"] is True
    assert rows[0]["program_page_url"] == "https://example.org/program"


def test_agency_and_contacts_come_from_first_page_that_has_them(runner):
    runner.ok(
        state(
            page(1, contact_email=" "),
            page(2, contact_phone="555-0100"),
            page(3, agency="Example Agency", contact_email="office@example.org"),
            page(4, agency="Other Agency"),
        )
    )
    (row,) = runner.rows("states")
    assert row["agency"] == "Example Agency"
    assert row["contact_phone"] == "555-0100"
    assert row["contact_email"] is None
    assert row["contact_source_url"] == "https://example.org/page2"


def test_no_contact_means_no_contact_source(runner):
    runner.ok(state(page(agency="Example Agency")))
    (row,) = runner.rows("states")
    assert all(row[c] is None for c in (*CONTACTS, "contact_source_url"))


def test_opportunity_columns_come_from_its_page_and_state(runner):
    second = page(2, opps=[opportunity("B")])
    second["extracted_by"] = "example/model-2"
    runner.ok(state(page(1, opps=[opportunity("A")]), second))
    rows = {r["title"]: r for r in runner.rows("opportunities")}
    assert rows["A"]["source_url"] == "https://example.org/page1"
    assert rows["A"]["extracted_by"] == MODEL
    assert rows["B"]["source_url"] == "https://example.org/page2"
    assert rows["B"]["extracted_by"] == "example/model-2"
    assert rows["B"]["last_checked"] == date(2026, 1, 5)
    assert rows["B"]["state_name"] == "State KY"
    for column, value in opportunity("A").items():
        assert rows["A"][column] == value


def test_funding_source_only_when_maximum_is_stated(runner):
    opps = [
        opportunity("A"),
        opportunity("B", funding_max=None),
        opportunity("C", funding_max=0),
    ]
    runner.ok(state(page(opps=opps)))
    got = {r["title"]: r["funding_source"] for r in runner.rows("opportunities")}
    assert got == {"A": "state_stated", "B": None, "C": "state_stated"}


def test_requirement_scope_and_exact_repeat_kept_once(runner):
    first = page(1, rules=[rule(quote="first")])
    repeat = page(2, rules=[rule(quote="second"), rule("Another rule.")])
    summary = runner.ok(state(first, repeat), federal(page(9, rules=[rule()])))
    rows = runner.rows("requirements")
    assert len(rows) == 3
    kept = [r for r in rows if r["state_abb"] == "KY" and "budget" in r["requirement"]]
    assert [(r["scope"], r["evidence_quote"], r["source_url"]) for r in kept] == [
        ("state", "first", "https://example.org/page1")
    ]
    us = [r for r in rows if r["state_abb"] == "US"]
    assert [(r["scope"], r["opportunity_id"]) for r in us] == [("federal", None)]
    assert summary["repeated_requirements"] == {"KY": 1}


def test_blanks_become_null_and_zero_stays_zero(runner):
    opp = opportunity(
        administering_agency="", eligible_applicants=[], application_contact=" \n"
    )
    runner.ok(state(page(opps=[opp], agency=""), program_page_url=""))
    (row,) = runner.rows("opportunities")
    assert row["administering_agency"] is None
    assert row["eligible_applicants"] is None
    assert row["application_contact"] is None
    assert row["funding_min"] == 0
    (st,) = runner.rows("states")
    assert st["agency"] is None and st["program_page_url"] is None


def test_quote_verified_follows_the_input_order(runner):
    first = {"requirements": [True, False], "evidence": [True, False, False]}
    second = {"requirements": [False, True], "evidence": [False, True]}
    pages = [
        page(
            n,
            rules=[rule(f"{n}-{i}") for i in range(len(flags["requirements"]))],
            quotes=[quote(text=f"{n}-{i}") for i in range(len(flags["evidence"]))],
            verified=flags,
        )
        for n, flags in ((1, first), (2, second))
    ]
    runner.ok(state(*pages))
    for table, column in (("requirements", "requirement"), ("evidence", "quote")):
        got = {r[column]: r["quote_verified"] for r in runner.rows(table)}
        assert got == {
            f"{n}-{i}": flag
            for n, flags in ((1, first), (2, second))
            for i, flag in enumerate(flags[table])
        }


# Attaching


def owners(runner, table: str, column: str) -> dict[str, str | None]:
    """Title of the grant each row belongs to, by the row's text."""
    titles = {r["opportunity_id"]: r["title"] for r in runner.rows("opportunities")}
    return {r[column]: titles.get(r["opportunity_id"]) for r in runner.rows(table)}


def test_index_picks_the_grant_on_its_own_page(runner):
    first = page(
        1,
        opps=[opportunity("A"), opportunity("B")],
        rules=[rule("a", grants=[0]), rule("b", grants=[1]), rule("all")],
        quotes=[quote(text="qa", grants=[0]), quote("close_date", "qb", grants=[1])],
    )
    second = page(
        2,
        opps=[opportunity("C")],
        rules=[rule("c", grants=[0])],
        quotes=[quote(text="qc", grants=[0])],
    )
    summary = runner.ok(state(first, second))
    assert owners(runner, "requirements", "requirement") == {
        "a": "A",
        "b": "B",
        "all": None,
        "c": "C",
    }
    assert owners(runner, "evidence", "quote") == {"qa": "A", "qb": "B", "qc": "C"}
    assert summary["unattached"] == {"KY": 1}


@pytest.mark.parametrize("titles", [[], ["A"], ["A", "B"]])
def test_empty_list_is_never_attached(runner, titles):
    summary = runner.ok(
        state(
            page(
                opps=[opportunity(t) for t in titles],
                rules=[rule()],
                quotes=[quote(), quote("contact_email", "office@example.org")],
            )
        )
    )
    rows = runner.rows("requirements") + runner.rows("evidence")
    assert [r["opportunity_id"] for r in rows] == [None] * 3
    assert summary["unattached"] == {"KY": 2}


def test_same_rule_on_two_grants_is_kept_twice(runner):
    rules = [rule(grants=[0]), rule(grants=[1]), rule(grants=[1])]
    opps = [opportunity("A"), opportunity("B")]
    summary = runner.ok(state(page(opps=opps, rules=rules)))
    assert len({r["opportunity_id"] for r in runner.rows("requirements")}) == 2
    assert summary["rows"]["requirements"] == 2
    assert summary["repeated_requirements"] == {"KY": 1}


def test_one_row_per_listed_grant(runner):
    source = page(
        opps=[opportunity("A"), opportunity("B"), opportunity("C")],
        rules=[rule("both", grants=[0, 1]), rule("all")],
        quotes=[quote(text="q", grants=[2, 0])],
        verified={"requirements": [True, False], "evidence": [True]},
    )
    summary = runner.ok(state(source))
    titles = {r["opportunity_id"]: r["title"] for r in runner.rows("opportunities")}

    def links(table, column):
        return {
            (r[column], titles.get(r["opportunity_id"]), r["quote_verified"])
            for r in runner.rows(table)
        }

    assert links("requirements", "requirement") == {
        ("both", "A", True),
        ("both", "B", True),
        ("all", None, False),
    }
    assert links("evidence", "quote") == {("q", "A", True), ("q", "C", True)}
    assert len({r["requirement_id"] for r in runner.rows("requirements")}) == 3
    assert summary["rows"]["requirements"] == 3 and summary["rows"]["evidence"] == 2
    assert summary["unattached"] == {"KY": 1}
    assert summary["repeated_requirements"] == {}


@pytest.mark.parametrize("grants", [[0, 0], [0, 0.0]])
@pytest.mark.parametrize(
    ("key", "name", "make"),
    [("rules", "requirements", rule), ("quotes", "evidence", quote)],
)
def test_repeated_index_stops_the_build(runner, key, name, make, grants):
    items = {key: [make(grants=grants)]}
    assert runner.fails(state(page(opps=[opportunity()], **items))) == {
        "error": "repeated_opportunity_index",
        "file": "KY.json",
        "location": f"$.pages[0].extraction.{name}[0].opportunity_indexes[1]",
    }


def test_one_bad_index_in_a_list_stops_the_build(runner):
    error = runner.fails(state(page(opps=[opportunity()], rules=[rule(grants=[0, 1])])))
    assert error["error"] == "opportunity_index_out_of_range"
    assert error["location"].endswith("requirements[0].opportunity_indexes[1]")


def test_whole_number_written_as_a_decimal_is_an_index(runner):
    runner.ok(state(page(opps=[opportunity("A")], rules=[rule("a", grants=[0.0])])))
    assert owners(runner, "requirements", "requirement") == {"a": "A"}


@pytest.mark.parametrize(
    ("key", "items"),
    [("rules", [rule(), rule(grants=[1])]), ("quotes", [quote(), quote(grants=[1])])],
)
def test_index_outside_the_page_stops_the_build(runner, key, items):
    # The second page's grant does not count: an index covers its own page only.
    error = runner.fails(
        state(
            page(1, opps=[opportunity("A")], **{key: items}),
            page(2, opps=[opportunity("B")]),
        )
    )
    name = {"rules": "requirements", "quotes": "evidence"}[key]
    assert error == {
        "error": "opportunity_index_out_of_range",
        "file": "KY.json",
        "location": f"$.pages[0].extraction.{name}[1].opportunity_indexes[0]",
    }


@pytest.mark.parametrize("field", CONTACTS)
def test_index_on_contact_evidence_stops_the_build(runner, field):
    bad = page(opps=[opportunity()], quotes=[quote(field, "x", grants=[0])])
    assert runner.fails(state(bad)) == {
        "error": "not_allowed",
        "file": "KY.json",
        "location": "$.pages[0].extraction.evidence[0].opportunity_indexes",
    }


def test_index_on_a_federal_rule_stops_the_build(runner):
    error = runner.fails(state(page()), federal(page(rules=[rule(grants=[0])])))
    assert error == {
        "error": "not_allowed",
        "file": "US.json",
        "location": "$.pages[0].extraction.requirements[0].opportunity_indexes",
    }


def test_contact_evidence_is_never_attached(runner):
    quotes = [quote(field, "x") for field in CONTACTS]
    summary = runner.ok(state(page(opps=[opportunity()], quotes=quotes)))
    assert [r["opportunity_id"] for r in runner.rows("evidence")] == [None] * 4
    assert summary["unattached"] == {}


# IDs


def test_opportunity_id_ignores_case_width_and_whitespace(runner):
    runner.ok(
        state(page(opps=[opportunity("  Ｅxample\u00a0 GRANT\n")])),
        state(page(opps=[opportunity("Example Grant")]), abb="TN"),
    )
    got = {r["state_abb"]: r["opportunity_id"] for r in runner.rows("opportunities")}
    assert got == {
        "KY": sha16("KY", "example grant"),
        "TN": sha16("TN", "example grant"),
    }


def test_requirement_id_uses_opportunity_or_state(runner):
    runner.ok(
        state(page(opps=[opportunity("G")], rules=[rule(grants=[0])])),
        state(page(rules=[rule()]), abb="TN"),
        federal(page(rules=[rule()])),
    )
    got = {r["state_abb"]: r["requirement_id"] for r in runner.rows("requirements")}
    tail = ("budget_rule", "Include a budget.")
    assert got == {
        "KY": sha16(sha16("KY", "g"), *tail),
        "TN": sha16("TN", *tail),
        "US": sha16("US", *tail),
    }


# The last release


def grants_by_title(runner) -> dict[str, dict]:
    return {r["title"]: r for r in runner.rows("opportunities")}


def test_first_release_sets_first_seen(runner):
    summary = runner.ok(state(page(opps=[opportunity()])), state(page(), abb="TN"))
    (row,) = runner.rows("opportunities")
    assert row["first_seen"] == date(2026, 1, 5)
    assert summary["grant_ids"] == {"KY": {"kept": 0, "new": 1, "flagged": 0}}


def test_kept_ids_still_join_the_tables(runner):
    longer = "Nursing Home Staff Training Grant"

    def source(title, text, *more):
        return page(
            opps=[opportunity(title), *more],
            rules=[rule(text, grants=[0]), rule(text)],
            quotes=[quote(text="q", grants=[0])],
        )

    us = page(9, rules=[rule("Federal, first wording.")])
    runner.ok(state(source("Staff Training Grant", "First wording.")), federal(us))
    before = {t: runner.rows(t) for t in TABLES}
    runner.next_release("2026-01-12")
    us = page(9, rules=[rule("Federal, second wording.")])
    summary = runner.ok(
        state(source(longer, "Second wording.", opportunity("Fans"))), federal(us)
    )
    rows = grants_by_title(runner)
    (old,) = before["opportunities"]
    assert rows[longer]["opportunity_id"] == old["opportunity_id"]
    assert rows[longer]["first_seen"] == date(2026, 1, 5)
    assert rows["Fans"]["first_seen"] == date(2026, 1, 12)
    assert owners(runner, "evidence", "quote") == {"q": longer}
    after = runner.rows("requirements")
    assert {r["requirement_id"]: r["opportunity_id"] for r in after} == {
        r["requirement_id"]: r["opportunity_id"] for r in before["requirements"]
    }
    assert {r["requirement"] for r in after} == {
        "Second wording.",
        "Federal, second wording.",
    }
    assert summary["grant_ids"] == {"KY": {"kept": 1, "new": 1, "flagged": 0}}


def test_reworded_title_equal_to_another_states_title(runner):
    longer = "Nursing Home Staff Training Grant"
    runner.ok(
        state(page(opps=[opportunity("Staff Training Grant")])),
        state(page(opps=[opportunity(longer)]), abb="TN"),
    )
    before = {r["state_abb"]: r["opportunity_id"] for r in runner.rows("opportunities")}
    runner.next_release("2026-01-12")
    runner.ok(
        state(page(opps=[opportunity(longer)])),
        state(page(opps=[opportunity(longer)]), abb="TN"),
    )
    after = {r["state_abb"]: r["opportunity_id"] for r in runner.rows("opportunities")}
    assert after == before
    assert len(set(after.values())) == 2


def test_flag_stays_and_is_counted_without_titles(runner):
    runner.ok(state(page(opps=[opportunity("Secret Program FY2026")])))
    runner.next_release("2026-01-12")
    for day in ("2026-01-19", "2026-01-26"):
        runner.write(state(page(opps=[opportunity("Secret Program FY2027")])))
        code, out, err = runner.run()
        assert (code, err) == (0, "")
        assert json.loads(out)["grant_ids"] == {
            "KY": {"kept": 1, "new": 0, "flagged": 1}
        }
        assert "Secret" not in out
        (row,) = runner.rows("opportunities")
        assert (row["review_status"], row["first_seen"]) == (
            "flagged",
            date(2026, 1, 5),
        )
        runner.next_release(day)


def test_input_order_does_not_change_an_id(runner):
    pages = [
        page(1, opps=[opportunity("A")], rules=[rule("Old.", quote="one")]),
        page(2, opps=[opportunity("B")], rules=[rule("Other.", quote="two")]),
    ]
    runner.ok(state(*pages))
    runner.next_release("2026-01-12")
    # The same reworded rule on both pages, but only one has the old quote.
    pages[0]["extraction"]["requirements"] = [rule("New.", quote="one")]
    pages[1]["extraction"]["requirements"] = [rule("New.", quote="three")]
    found = []
    for order in (pages, pages[::-1]):
        runner.ok(state(*order))
        ids = {
            r["requirement"]: r["requirement_id"] for r in runner.rows("requirements")
        }
        titles = {t: r["opportunity_id"] for t, r in grants_by_title(runner).items()}
        found.append((ids, titles))
    assert found[0] == found[1]
    assert found[0][0] == {"New.": sha16("KY", "budget_rule", "Old.")}


def test_same_input_after_a_release_is_byte_identical(runner):
    runner.ok(*full_input())
    first = contents(runner.output)
    runner.next_release(runner.release)
    summary = runner.ok(*full_input())
    second = contents(runner.output)
    # Only the feed differs: its "first release" entry is gone.
    assert first.pop("feed.xml") != second.pop("feed.xml")
    assert second == first
    assert summary["grant_ids"] == {
        "IN": {"kept": 1, "new": 0, "flagged": 0},
        "KY": {"kept": 2, "new": 0, "flagged": 0},
    }


def test_repeated_rule_does_not_depend_on_page_order(runner, tmp_path):
    def repeats(n, *rows):
        flags = {"requirements": [flag for _, flag in rows], "evidence": []}
        return page(n, rules=[rule("Old.", quote=q) for q, _ in rows], verified=flags)

    unchecked = page(1, rules=[rule("Old.", quote="a")])
    pages = [
        unchecked,
        repeats(1, ("a", False)),
        repeats(3, ("b", True)),
        repeats(2, ("d", True), ("c", True)),
    ]
    start, found = runner.output, []
    for name, order in (("one", pages), ("two", pages[::-1])):
        runner.previous, runner.output = None, start.with_name(name)
        runner.release = "2026-01-05"
        runner.ok(state(*order))
        (row,) = runner.rows("requirements")
        assert (row["quote_verified"], row["source_url"], row["evidence_quote"]) == (
            True,
            "https://example.org/page2",
            "c",
        )
        now = contents(runner.output)
        runner.next_release("2026-01-12")
        runner.output = start.with_name(f"{name}-next")
        runner.ok(state(page(rules=[rule("New.", quote="c")])))
        (after,) = runner.rows("requirements")
        assert after["requirement_id"] == row["requirement_id"]
        found.append((now, contents(runner.output)))
    assert found[0] == found[1]


def test_unverified_repeats_do_not_depend_on_page_order(runner):
    pages = [page(1, rules=[rule()]), page(1, rules=[rule()])]
    pages[1]["quote_verified"] = {"requirements": [False], "evidence": []}
    for order in (pages, pages[::-1]):
        runner.ok(state(*order))
        assert runner.rows("requirements")[0]["quote_verified"] is False


def linked_input() -> list[dict]:
    """Grants, rules and evidence that point to each other."""
    source = page(
        opps=[opportunity()],
        rules=[rule(grants=[0]), rule()],
        quotes=[quote(grants=[0]), quote()],
    )
    return [state(source), federal(page(caps=[cap()]))]


# Columns that matching never uses: the whole file must still be read.
UNUSED = {
    "opportunities": "state_name",
    "requirements": "scope",
    "states": "state_name",
    "federal_caps": "source_url",
    "evidence": "field",
}


def flip_a_block(path: Path) -> None:
    """Damage the data of one unused column. The footer stays intact."""
    with duckdb.connect() as conn:
        ((start, size),) = conn.execute(
            "SELECT coalesce(dictionary_page_offset, data_page_offset), "
            "total_compressed_size FROM parquet_metadata(?) WHERE path_in_schema = ?",
            [str(path), UNUSED[path.stem]],
        ).fetchall()
    data = bytearray(path.read_bytes())
    data[start : start + size] = b"\xff" * size
    path.write_bytes(data)


@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize(
    "damage", [Path.unlink, lambda path: path.write_bytes(b"PAR1"), flip_a_block]
)
def test_damaged_last_release_stops_the_build(runner, table, damage):
    runner.ok(*linked_input())
    runner.next_release("2026-01-12")
    damage(runner.previous / f"{table}.parquet")
    assert runner.fails(*linked_input()) == {
        "error": "previous_unreadable",
        "file": f"{table}.parquet",
        "location": "$",
    }


def test_missing_last_release_folder_stops_the_build(runner, tmp_path):
    runner.previous = tmp_path / "nowhere"
    assert runner.fails(state(page()))["error"] == "previous_unreadable"


@pytest.mark.parametrize(
    ("table", "query"),
    [
        (table, query)
        for table, queries in {
            "opportunities": [
                "SELECT * EXCLUDE (first_seen) FROM old",
                "SELECT *, 1 AS extra FROM old",
                "SELECT * REPLACE ('2026-01-05' AS first_seen) FROM old",
                "SELECT * REPLACE ('maybe' AS review_status) FROM old",
                "FROM old UNION ALL FROM old",
                "SELECT * REPLACE (NULL::DATE AS first_seen) FROM old",
                "SELECT * REPLACE ('' AS opportunity_id) FROM old",
                "SELECT * REPLACE (' ' AS title) FROM old",
                "SELECT * REPLACE (NULL::VARCHAR AS state_abb) FROM old",
            ],
            "requirements": [
                "FROM old UNION ALL FROM old",
                "SELECT * REPLACE ('maybe' AS kind) FROM old",
                "SELECT * REPLACE (NULL::VARCHAR AS kind) FROM old",
                "SELECT * REPLACE (' ' AS requirement) FROM old",
                "SELECT * REPLACE (' ' AS requirement_id) FROM old LIMIT 1",
                "SELECT * REPLACE ('gone' AS opportunity_id) FROM old",
                "SELECT * REPLACE ('' AS opportunity_id) FROM old",
            ],
            "evidence": ["SELECT * REPLACE ('gone' AS opportunity_id) FROM old"],
            "states": ["SELECT * EXCLUDE (state_name) FROM old"],
        }.items()
        for query in queries
    ],
)
def test_last_release_with_wrong_content_stops_the_build(runner, table, query):
    runner.ok(*linked_input())
    runner.next_release("2026-01-12")
    path = str(runner.previous / f"{table}.parquet")
    with duckdb.connect() as conn:
        conn.execute("CREATE TABLE old AS FROM read_parquet(?)", [path])
        conn.sql(query).write_parquet(path)
    assert runner.fails(*linked_input()) == {
        "error": "previous_invalid",
        "file": f"{table}.parquet",
        "location": "$",
    }


@pytest.mark.parametrize(
    ("name", "decoy"), [("v[1]", "v1"), ("v*", "vx"), ("v?", "vx")]
)
def test_special_characters_in_the_last_release_path(runner, name, decoy):
    work = runner.output.parent
    for folder, title in ((decoy, "Decoy"), (name, "Staff Training Grant")):
        runner.output = work / folder
        runner.ok(state(page(opps=[opportunity(title)])))
    runner.next_release("2026-01-12")
    summary = runner.ok(state(page(opps=[opportunity("Staff Training Grant")])))
    assert summary["grant_ids"] == {"KY": {"kept": 1, "new": 0, "flagged": 0}}


# Null until a later issue


def test_later_columns_are_null(runner):
    runner.ok(
        state(
            page(
                opps=[opportunity(funding_max=None)],
                rules=[rule()],
                quotes=[quote()],
            )
        )
    )
    (opp,) = runner.rows("opportunities")
    for column in (
        "review_status",
        "funding_max",
        "funding_source",
    ):
        assert opp[column] is None, column
    (st,) = runner.rows("states")
    assert st["contact_verified"] is None
    assert runner.rows("requirements")[0]["quote_verified"] is None
    assert runner.rows("evidence")[0]["quote_verified"] is None


def test_contact_verified_is_copied(runner):
    runner.ok(state(page(contact_phone="555-0100"), contact_verified="2026-01-04"))
    assert runner.rows("states")[0]["contact_verified"] == date(2026, 1, 4)


# Dates and status


def found_dates(runner) -> dict[str, tuple]:
    def text(value):
        return value and str(value)

    return {
        r["title"]: (
            text(r["open_date"]),
            r["open_date_basis"],
            text(r["close_date"]),
            r["close_date_basis"],
            r["status"],
        )
        for r in runner.rows("opportunities")
    }


def dated_page(opps, quotes, verified=True):
    flags = {"requirements": [], "evidence": [verified] * len(quotes)}
    return page(opps=opps, quotes=quotes, verified=flags)


NO_DATES = (None, "unknown", None, "unknown")


def closes(day: str, status: str) -> tuple:
    return (None, "unknown", day, "stated", status)


@pytest.mark.parametrize(
    ("release", "indiana"),
    [
        ("2026-12-31", ("2026-11-01", "derived", "2026-12-31", "derived", "open")),
        ("2027-01-01", ("2027-03-01", "derived", "2027-04-30", "derived", "upcoming")),
    ],
)
def test_saved_answers_give_the_agreed_dates(runner, release, indiana):
    records = []
    for folder in sorted(p for p in STATES.iterdir() if p.is_dir()):
        answer = json.loads((folder / "expected.json").read_text())["expected"]
        flags = {k: [True] * len(answer[k]) for k in ("requirements", "evidence")}
        one = page(verified=flags) | {"extraction": answer}
        records.append(state(one, abb=folder.name))
    assert len(records) == 9
    runner.release = release
    summary = runner.ok(*records)
    got = {}
    dates = found_dates(runner)
    for row in runner.rows("opportunities"):
        got.setdefault(row["state_abb"], {})[row["title"]] = dates[row["title"]]
    fans = "Portable Fans and Portable Air Cleaners Application"
    unknown = (*NO_DATES, "unknown")
    assert got["TN"].pop(fans) == unknown
    assert {abb: set(rows.values()) for abb, rows in got.items()} == {
        "AZ": {(*NO_DATES, "open")},
        "KY": {(*NO_DATES, "open")},
        "IN": {indiana},
        "TN": {closes("2026-09-25", "closed")},
        "MO": {closes("2026-04-01", "closed")},
        "IL": {unknown},
        "OH": {unknown},
        "WV": {unknown},
    }
    counts = {r["state_abb"]: r["open_count"] for r in runner.rows("states")}
    assert counts == dict.fromkeys(counts, 0) | {
        "AZ": 1,
        "KY": 1,
        "IN": int(indiana[-1] == "open"),
    }
    assert summary["unused_date_quotes"] == {}


def test_each_grant_gets_its_own_quotes(runner):
    opps = [opportunity(t, intake_type=None) for t in ("A", "B", "C", "D")]
    quotes = [
        quote("close_date", "January 4, 2026", grants=[0]),
        quote("close_date", "January 31, 2026", grants=[1, 2]),
        quote("open_date", "January 2, 2026", grants=[2]),
    ]
    summary = runner.ok(state(dated_page(opps, quotes)))
    assert found_dates(runner) == {
        "A": closes("2026-01-04", "closed"),
        "B": closes("2026-01-31", "unknown"),
        "C": ("2026-01-02", "stated", "2026-01-31", "stated", "open"),
        "D": (*NO_DATES, "unknown"),
    }
    assert runner.rows("states")[0]["open_count"] == 1
    assert summary["unused_date_quotes"] == {}


@pytest.mark.parametrize("verified", [False, None])
def test_unverified_date_is_not_used(runner, verified):
    quotes = [quote("close_date", "January 4, 2026", grants=[0])]
    source = dated_page([opportunity()], quotes, verified)
    if verified is None:
        source["quote_verified"] = None
    summary = runner.ok(state(source))
    assert found_dates(runner) == {"Example Grant": (*NO_DATES, "open")}
    assert summary["unused_date_quotes"] == {"KY": 1}


def test_unused_date_quotes_are_counted_without_their_text(runner):
    opps = [opportunity("A", intake_type=None), opportunity("B", intake_type=None)]
    quotes = [
        quote("close_date", "January 31, 2026", grants=[0]),
        quote("close_date", "January 31, 2026"),  # no grant
        quote("close_date", "secret words", grants=[0, 1]),  # no date
        quote("open_date", "March 1", grants=[1]),  # no year to give it
        quote("title", "secret words", grants=[0]),  # not a date quote
    ]
    runner.write(state(dated_page(opps, quotes)), state(page(), abb="TN"))
    code, out, err = runner.run()
    assert (code, err) == (0, "")
    assert json.loads(out)["unused_date_quotes"] == {"KY": 3}
    assert "secret" not in out


def test_quote_is_unused_when_its_own_column_is_blank(runner):
    # 2027 has no February 29: only the closing stays blank.
    quotes = [
        quote("open_date", "February 1", grants=[0]),
        quote("close_date", "February 29", grants=[0]),
    ]
    runner.release = "2027-01-01"
    opps = [opportunity(intake_type="annual_cycle")]
    summary = runner.ok(state(dated_page(opps, quotes)))
    assert summary["unused_date_quotes"] == {"KY": 1}
    both_ends = [quote("close_date", "February 1 to February 29", grants=[0])]
    summary = runner.ok(state(dated_page(opps, both_ends)))
    assert summary["unused_date_quotes"] == {}


def test_closing_before_opening_is_not_repaired(runner):
    quotes = [
        quote("open_date", "May 1, 2026", grants=[0]),
        quote("close_date", "April 1, 2026", grants=[0]),
    ]
    runner.ok(state(dated_page([opportunity()], quotes)))
    (row,) = runner.rows("opportunities")
    assert (row["open_date"], row["close_date"]) == (date(2026, 5, 1), date(2026, 4, 1))


def test_failed_state_gets_its_status_from_the_new_release_date(runner):
    quotes = [quote("close_date", "January 31, 2026", grants=[0])]
    record = state(
        dated_page([opportunity()], quotes),
        fetch_status="failed",
        last_checked="2025-12-01",
    )
    for release, expected, count in (
        ("2026-01-31", "open", 1),
        ("2026-02-01", "closed", 0),
    ):
        runner.release = release
        runner.ok(record)
        (row,) = runner.rows("opportunities")
        assert (row["status"], row["close_date"]) == (expected, date(2026, 1, 31))
        (st,) = runner.rows("states")
        assert (st["open_count"], st["fetch_status"]) == (count, "failed")


# Awkward cases


def test_no_public_page(runner):
    runner.ok(
        state(
            has_public_page=False,
            program_page_url=None,
            fetch_status="no_public_page",
            last_checked=None,
        )
    )
    (row,) = runner.rows("states")
    assert row["has_public_page"] is False
    assert row["fetch_status"] == "no_public_page"
    assert row["opportunity_count"] == 0
    assert all(row[c] is None for c in (*CONTACTS, "contact_source_url"))


def test_failed_fetch_keeps_earlier_rows(runner):
    runner.ok(
        state(
            page(opps=[opportunity()], rules=[rule()], quotes=[quote()]),
            fetch_status="failed",
            last_checked="2025-12-01",
        )
    )
    (row,) = runner.rows("states")
    assert (row["fetch_status"], row["last_checked"]) == ("failed", date(2025, 12, 1))
    (opp,) = runner.rows("opportunities")
    assert opp["last_checked"] == date(2025, 12, 1)
    assert len(runner.rows("requirements")) == len(runner.rows("evidence")) == 1


def test_failed_fetch_without_earlier_pages(runner):
    summary = runner.ok(state(fetch_status="failed", last_checked=None))
    assert runner.rows("states")[0]["last_checked"] is None
    assert summary["rows"] == dict.fromkeys(TABLES, 0) | {"states": 1}


def test_page_without_a_grant(runner):
    runner.ok(state(page(contact_email="office@example.org")))
    (row,) = runner.rows("states")
    assert row["contact_email"] == "office@example.org"
    assert row["opportunity_count"] == 0
    assert runner.rows("opportunities") == []


def test_two_grants_on_one_page(runner):
    runner.ok(state(page(opps=[opportunity("A"), opportunity("B")])))
    assert {r["title"] for r in runner.rows("opportunities")} == {"A", "B"}
    assert runner.rows("states")[0]["opportunity_count"] == 2


def test_one_state_with_two_pages(runner):
    runner.ok(state(page(1, opps=[opportunity("A")]), page(2, opps=[opportunity("B")])))
    assert len({r["source_url"] for r in runner.rows("opportunities")}) == 2
    assert runner.rows("states")[0]["opportunity_count"] == 2


def test_missing_amount_is_null_in_both_formats(runner):
    runner.ok(state(page(opps=[opportunity(funding_min=None, funding_max=None)])))
    (row,) = runner.rows("opportunities")
    assert row["funding_min"] is None and row["funding_max"] is None
    (text,) = runner.csv("opportunities")
    assert text["funding_min"] == text["funding_max"] == ""


def dictionary_columns() -> dict[str, list[tuple[str, str]]]:
    conn = duckdb.connect()
    create_tables(conn)
    return {
        t: [r[:2] for r in conn.execute(f"DESCRIBE {t}").fetchall()] for t in TABLES
    }


def test_empty_tables_keep_columns_order_and_types(runner):
    runner.ok(state(page()))
    for table, expected in dictionary_columns().items():
        path = str(runner.output / f"{table}.parquet")
        found = duckdb.connect().execute("DESCRIBE FROM read_parquet(?)", [path])
        assert [r[:2] for r in found.fetchall()] == expected
        header = (runner.output / f"{table}.csv").read_text().splitlines()[0]
        assert header == ",".join(name for name, _ in expected)
        if table != "states":
            assert runner.rows(table) == runner.csv(table) == []


def test_federal_caps_rows(runner):
    source = page(caps=[cap(cap_per_facility_per_year=0)])
    runner.ok(state(page()), federal(source))
    assert runner.rows("federal_caps") == [
        {
            "category": "Example category",
            "cap_per_facility_per_year": Decimal(0),
            "multi_year_max": None,
            "max_duration_months": 36,
            "source_url": "https://example.org/page1",
        }
    ]


# The build stops


def test_missing_input_directory(runner):
    code, _, err = runner.run()
    assert code == 1
    assert json.loads(err)["error"] == "input_missing"
    assert not runner.output.parent.exists()


def test_no_state_file(runner):
    runner.input.mkdir()
    assert runner.fails()["error"] == "no_state_file"
    assert runner.fails(federal(page()))["error"] == "no_state_file"


@pytest.mark.parametrize(
    "raw", [b"{", b"\xff", b'{"state_abb": NaN}', b'{"state_abb": "\\ud800"}', b""]
)
def test_invalid_json(runner, raw):
    runner.input.mkdir()
    (runner.input / "KY.json").write_bytes(raw)
    error = runner.fails()
    assert (error["error"], error["file"]) == ("invalid_json", "KY.json")


def test_file_name_must_match_state(runner):
    runner.input.mkdir()
    (runner.input / "TN.json").write_text(json.dumps(state(page())))
    assert runner.fails() == {
        "error": "name_mismatch",
        "file": "TN.json",
        "location": "$.state_abb",
    }


def without(record: dict, key: str) -> dict:
    return {k: v for k, v in record.items() if k != key}


def extraction_with(key: str, value) -> dict:
    p = page()
    p["extraction"][key] = value
    return p


@pytest.mark.parametrize(
    ("record", "location"),
    [
        (without(state(page()), "last_checked"), "$.last_checked"),
        (state(page(), extra=1), "$"),
        (state(page(), last_checked="2026-02-30"), "$.last_checked"),
        (state(page(), last_checked="01/05/2026"), "$.last_checked"),
        (state(page(), fetch_status="maybe"), "$.fetch_status"),
        (state(without(page(), "extracted_by")), "$.pages[0].extracted_by"),
        (
            state(extraction_with("evidence", [quote("status")])),
            "$.pages[0].extraction.evidence[0].field",
        ),
        (
            state(extraction_with("opportunities", [opportunity(funding_max=-1)])),
            "$.pages[0].extraction.opportunities[0].funding_max",
        ),
        (
            state(page(), page(opps=[without(opportunity(), "title")])),
            "$.pages[1].extraction.opportunities[0].title",
        ),
    ],
)
def test_schema_violation(runner, record, location):
    error = runner.fails(record)
    assert error["error"].startswith("schema:")
    assert (error["file"], error["location"]) == ("KY.json", location)


def test_us_file_rejects_state_keys(runner):
    us = federal() | {"state_name": "United States"}
    error = runner.fails(state(page()), us)
    assert error["error"] == "schema:additionalProperties"
    assert error["file"] == "US.json"


@pytest.mark.parametrize(
    ("record", "location"),
    [
        (state(page(), has_public_page=False), "$.has_public_page"),
        (state(fetch_status="no_public_page"), "$.has_public_page"),
        (
            state(page(), has_public_page=False, fetch_status="no_public_page"),
            "$.pages",
        ),
        (state(), "$.pages"),
        (state(page(), last_checked=None), "$.last_checked"),
    ],
)
def test_contradictions(runner, record, location):
    error = runner.fails(record)
    assert (error["error"], error["location"]) == ("contradiction", location)


@pytest.mark.parametrize(
    ("flags", "key"),
    [
        ({"requirements": [], "evidence": [True]}, "requirements"),
        ({"requirements": [True], "evidence": [True, True]}, "evidence"),
    ],
)
def test_quote_verified_length(runner, flags, key):
    error = runner.fails(state(page(rules=[rule()], quotes=[quote()], verified=flags)))
    assert error["error"] == "quote_verified_length"
    assert error["location"] == f"$.pages[0].quote_verified.{key}"


def with_urls(p: dict, **urls) -> dict:
    keys = ("opportunities", "requirements", "evidence")
    default = {k: ["https://example.org/x"] * len(p["extraction"][k]) for k in keys}
    return p | {"source_urls": default | urls}


@pytest.mark.parametrize("key", ["opportunities", "requirements", "evidence"])
def test_source_urls_length(runner, key):
    full = page(opps=[opportunity()], rules=[rule()], quotes=[quote()])
    error = runner.fails(state(with_urls(full, **{key: []})))
    assert error["error"] == "source_urls_length"
    assert error["location"] == f"$.pages[0].source_urls.{key}"


def test_each_row_gets_its_own_source_url(runner):
    full = page(
        opps=[opportunity("A"), opportunity("B")],
        rules=[rule("Both.", grants=[0, 1]), rule("Second.", grants=[1])],
        quotes=[quote(grants=[1])],
        agency="Example Agency",
        contact_email="office@example.org",
    )
    urls = {
        "opportunities": ["https://example.org/a", "https://example.org/b"],
        "requirements": ["https://example.org/r1", "https://example.org/r2"],
        "evidence": ["https://example.org/e"],
    }
    runner.ok(state(with_urls(full, **urls)))
    grants = {r["title"]: r["source_url"] for r in runner.rows("opportunities")}
    assert grants == dict(zip("AB", urls["opportunities"], strict=True))
    rules = [(r["requirement"], r["source_url"]) for r in runner.rows("requirements")]
    assert sorted(rules) == [
        ("Both.", "https://example.org/r1"),
        ("Both.", "https://example.org/r1"),
        ("Second.", "https://example.org/r2"),
    ]
    assert runner.rows("evidence")[0]["source_url"] == "https://example.org/e"
    # State contacts keep the page's single URL.
    assert runner.rows("states")[0]["contact_source_url"] == full["source_url"]


def test_contacts_get_their_own_source_url(runner):
    full = page(contact_email="cmp@example.gov")
    url = "https://example.gov/contacts"
    error = runner.fails(state(with_urls(full, state=[url])))
    assert error["location"] == "$.pages[0].source_urls.state"
    runner.ok(state(with_urls(full, state=url)))
    assert runner.rows("states")[0]["contact_source_url"] == url


def test_extracted_from_is_checked_and_ignored(runner):
    record = state(page(opps=[opportunity()]))
    runner.ok(record)
    files = {name: (runner.output / name).read_bytes() for name in FILES}
    source = {"pages": {"https://example.org/1": "a" * 64}, "setting": "b" * 64}
    runner.ok(record | {"extracted_from": source})
    assert {name: (runner.output / name).read_bytes() for name in FILES} == files

    runner.output = runner.output.with_name("other")
    error = runner.fails(record | {"extracted_from": source | {"setting": "x"}})
    assert error["location"] == "$.extracted_from.setting"


def test_blank_title(runner):
    error = runner.fails(state(page(opps=[opportunity(" \u00a0")])))
    assert error["error"] == "blank_title"
    assert error["location"] == "$.pages[0].extraction.opportunities[0].title"


@pytest.mark.parametrize("abb", ["KY", "US"])
def test_blank_rule_sentence(runner, abb):
    bad = page(rules=[rule(), rule(" \u00a0")])
    records = [state(bad)] if abb == "KY" else [state(page()), federal(bad)]
    assert runner.fails(*records) == {
        "error": "blank_requirement",
        "file": f"{abb}.json",
        "location": "$.pages[0].extraction.requirements[1].requirement",
    }


def test_same_opportunity_id_twice(runner):
    error = runner.fails(
        state(page(opps=[opportunity("A b")]), page(2, opps=[opportunity("a  B")]))
    )
    assert error["error"] == "duplicate_opportunity"
    assert error["location"] == "$.pages[1].extraction.opportunities[0].title"


def test_state_file_with_federal_caps(runner):
    error = runner.fails(state(page(caps=[cap()])))
    assert error == {
        "error": "not_allowed",
        "file": "KY.json",
        "location": "$.pages[0].extraction.federal_caps",
    }


@pytest.mark.parametrize(
    ("bad", "key"),
    [
        (page(opps=[opportunity()]), "opportunities"),
        (page(quotes=[quote()]), "evidence"),
        (page(agency="CMS"), "state.agency"),
        (page(contact_phone="555-0100"), "state.contact_phone"),
    ],
)
def test_us_file_with_state_content(runner, bad, key):
    error = runner.fails(state(page()), federal(bad))
    assert (error["error"], error["file"]) == ("not_allowed", "US.json")
    assert error["location"] == f"$.pages[0].extraction.{key}"


@pytest.mark.parametrize("amount", [10**12, 10**400, 1e300])
def test_amount_too_large(runner, amount):
    error = runner.fails(state(page(opps=[opportunity(funding_max=amount)])))
    assert error == {
        "error": "rejected_value",
        "file": "KY.json",
        "location": "$.pages[0].extraction.opportunities[0]",
    }


def write_amount(runner, number: str) -> None:
    record = json.dumps(state(page(opps=[opportunity(funding_max=123456)])))
    runner.input.mkdir()
    (runner.input / "KY.json").write_text(record.replace("123456", number))


@pytest.mark.parametrize(
    "number",
    [
        "1e-400",
        "-1e-400",
        "0.004",
        "-0.004",
        "0.005",
        "0.0099999999999999999",
        "0.0099999999999999999999999999999",
        "1e-1000027",
    ],
)
def test_amount_that_would_become_zero(runner, number):
    write_amount(runner, number)
    assert runner.fails() == {
        "error": "number_below_one_cent",
        "file": "KY.json",
        "location": "$",
    }


@pytest.mark.parametrize(
    "number",
    ["1E-99999999999999999999", "1E99999999999999999999", "1e1000000", "-1e400"],
)
def test_number_out_of_range(runner, number):
    write_amount(runner, number)
    assert runner.fails() == {
        "error": "number_out_of_range",
        "file": "KY.json",
        "location": "$",
    }


@pytest.mark.parametrize("number", ["0", "0.00", "0e5", "0.01"])
def test_zero_and_one_cent_are_kept(runner, number):
    write_amount(runner, number)
    assert runner.ok()["rows"]["opportunities"] == 1
    (row,) = runner.rows("opportunities")
    assert row["funding_max"] == Decimal(number)
    assert row["funding_source"] == "state_stated"


def test_repeated_federal_category(runner):
    error = runner.fails(state(page()), federal(page(caps=[cap(), cap()])))
    assert error["location"] == "$.pages[0].extraction.federal_caps[1]"


def test_errors_never_print_the_value(runner):
    secret = "private-person@example.org"
    bad = [
        state(page(), fetch_status=secret),
        state(page(contact_email=[secret])),
        state(page(opps=[opportunity(application_method=secret)])),
        state(page(), **{secret: 1}),
        state(page(opps=[opportunity(funding_max=10**12, application_contact=secret)])),
    ]
    for record in bad:
        assert secret not in json.dumps(runner.fails(record))


# Output


def full_input() -> list[dict]:
    return [
        state(
            page(
                1,
                opps=[opportunity("Zeta, “quoted”"), opportunity("Alpha")],
                rules=[rule(f"Rule {i}") for i in range(20)],
                quotes=[quote("title", "b"), quote("title", "a"), quote()],
                agency="Example Agency",
            )
        ),
        state(
            dated_page(
                [opportunity(intake_type="annual_cycle")],
                [quote("open_date", "March 1 to April 30", grants=[0])],
            ),
            abb="IN",
        ),
        federal(page(3, caps=[cap("Z"), cap("A")], rules=[rule()])),
    ]


def test_all_files_with_csv_format(runner):
    runner.ok(state(page(opps=[opportunity("Café, one")], rules=[rule()])))
    assert sorted(p.name for p in runner.output.iterdir()) == FILES
    (row,) = runner.csv("opportunities")
    assert row["title"] == "Café, one"
    assert row["last_checked"] == "2026-01-05"
    assert row["eligible_applicants"] == "nursing_facility|nonprofit"
    assert row["open_date"] == ""
    assert row["status"] == "open"
    assert Decimal(row["funding_min"]) == 0


def test_rows_are_sorted(runner):
    runner.ok(*full_input())
    keys = {
        "opportunities": "opportunity_id",
        "requirements": "requirement_id",
        "states": "state_abb",
        "federal_caps": "category",
    }
    for table, key in keys.items():
        for rows in (runner.rows(table), runner.csv(table)):
            values = [r[key] for r in rows]
            assert len(values) > 1
            assert values == sorted(values)
    evidence = [tuple(r.values()) for r in runner.rows("evidence")]
    assert evidence == sorted(evidence, key=lambda r: [(v is None, v or "") for v in r])
    assert evidence[0][0] is not None and evidence[-1][0] is None


def contents(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in folder.iterdir()}


def test_two_builds_are_byte_identical(runner, tmp_path):
    runner.ok(*full_input())
    first = contents(runner.output)
    runner.output = tmp_path / "again"
    runner.ok(*copy.deepcopy(full_input()))
    assert contents(runner.output) == first


@pytest.mark.parametrize("error", [OSError("disk full"), duckdb.IOException("full")])
def test_failure_on_last_write_changes_nothing(runner, monkeypatch, error):
    runner.ok(*full_input())
    before = contents(runner.output)
    real, calls = build_module._write_file, []

    def fail_on_last(conn, texts, path):
        calls.append(path)
        if len(calls) == len(FILES):
            raise error
        real(conn, texts, path)

    monkeypatch.setattr(build_module, "_write_file", fail_on_last)
    runner.write(state(page(opps=[opportunity("Changed")])))
    code, out, err = runner.run()
    assert (code, out) == (1, "")
    assert json.loads(err)["error"] == "write_failed"
    assert len(calls) == len(FILES)
    assert calls[0].parent.parent == runner.output.parent
    assert contents(runner.output) == before
    assert list(runner.output.parent.iterdir()) == [runner.output]


def break_moves(monkeypatch, first: int, last: int, error, after=False) -> None:
    """Make the moves numbered `first` to `last` fail, before or after moving."""
    real, calls = Path.replace, []

    def replace(self, target):
        calls.append(target)
        broken = first <= len(calls) <= last
        if after or not broken:
            real(self, target)
        if broken:
            raise error

    monkeypatch.setattr(Path, "replace", replace)


def earlier_output(runner) -> dict[str, bytes]:
    """A last build without a feed, next to a file of someone else."""
    runner.ok(*full_input())
    (runner.output / "feed.xml").unlink()
    (runner.output / "manifest.json").write_text("keep")
    return contents(runner.output)


@pytest.mark.parametrize("move", range(1, len(FILES) + 1))
@pytest.mark.parametrize("earlier", [True, False])
@pytest.mark.parametrize(
    ("error", "after"),
    [
        (OSError("full"), False),
        (KeyboardInterrupt(), False),
        (KeyboardInterrupt(), True),
    ],
)
def test_failed_move_changes_nothing(runner, monkeypatch, move, earlier, error, after):
    before = earlier_output(runner) if earlier else None
    runner.write(state(page(opps=[opportunity("Changed")])))
    break_moves(monkeypatch, move, move, error, after)
    if isinstance(error, OSError):
        code, out, err = runner.run()
        assert (code, out) == (1, "")
        assert json.loads(err)["error"] == "write_failed"
    else:
        with pytest.raises(KeyboardInterrupt):
            runner.run()
    if earlier:
        assert contents(runner.output) == before
        assert list(runner.output.parent.iterdir()) == [runner.output]
    else:
        assert not runner.output.parent.exists()  # the build made this one too


@pytest.mark.parametrize("undo_error", [OSError("full"), KeyboardInterrupt()])
def test_failed_undo_keeps_the_earlier_files(runner, monkeypatch, undo_error):
    before = earlier_output(runner)
    runner.write(state(page(opps=[opportunity("Changed")])))
    # Move 4 fails, then putting back the first of the 3 moved files.
    break_moves(monkeypatch, 4, 5, undo_error)
    code, out, err = runner.run()
    assert (code, out) == (1, "")
    (kept,) = (p for p in runner.output.parent.iterdir() if p != runner.output)
    assert json.loads(err) == {
        "error": "output_incomplete",
        "file": "opportunities.parquet",
        "location": kept.name,
    }
    assert str(runner.output.parent) not in err
    now = contents(runner.output)
    assert [name for name in before if now[name] != before[name]] == [
        "opportunities.parquet"
    ]
    saved = kept / "old" / "opportunities.parquet"
    assert saved.read_bytes() == before["opportunities.parquet"]


def test_failed_undo_on_a_first_build(runner, monkeypatch):
    def unlink(self, missing_ok=False):
        raise PermissionError

    runner.write(state(page()))
    break_moves(monkeypatch, 2, 2, OSError("full"))
    monkeypatch.setattr(Path, "unlink", unlink)
    code, _, err = runner.run()
    assert (code, json.loads(err)["error"]) == (1, "output_incomplete")
    assert [p.name for p in runner.output.iterdir()] == ["opportunities.parquet"]


def test_bad_input_leaves_old_files(runner):
    runner.ok(*full_input())
    before = contents(runner.output)
    runner.write(state(page(opps=[opportunity("")])))
    assert runner.run()[0] == 1
    assert contents(runner.output) == before


def test_output_path_is_a_file(runner):
    runner.output.parent.mkdir()
    runner.output.write_text("keep")
    runner.write(state(page()))
    code, _, err = runner.run()
    assert (code, json.loads(err)["error"]) == (1, "write_failed")
    assert runner.output.read_text() == "keep"


@pytest.mark.parametrize("name", ["evidence.csv", "changes.csv", "feed.xml"])
def test_blocked_destination_changes_nothing(runner, name):
    runner.ok(*full_input())
    blocked = runner.output / name
    blocked.unlink()
    before = contents(runner.output)
    blocked.mkdir()
    runner.write(state(page(opps=[opportunity("Changed")])))
    code, out, err = runner.run()
    assert (code, out) == (1, "")
    error = json.loads(err)
    assert (error["error"], error["file"]) == ("write_failed", name)
    assert blocked.is_dir()
    blocked.rmdir()
    assert contents(runner.output) == before
    assert list(runner.output.parent.iterdir()) == [runner.output]


def test_other_output_files_are_left_alone(runner):
    runner.output.mkdir(parents=True)
    (runner.output / "manifest.json").write_text("keep")
    runner.ok(state(page()))
    assert (runner.output / "manifest.json").read_text() == "keep"
    assert len(list(runner.output.iterdir())) == len(FILES) + 1


def test_success_prints_row_counts(runner):
    summary = runner.ok(*full_input())
    assert summary["rows"] == {
        "opportunities": 3,
        "requirements": 21,
        "states": 2,
        "federal_caps": 2,
        "evidence": 4,
    }
    assert summary["unattached"] == {"KY": 23}


@pytest.mark.parametrize("args", [[], ["--input", "x"], ["--output", "x"]])
def test_missing_arguments_exit_2(args):
    with pytest.raises(SystemExit) as exc:
        main(["build", *args])
    assert exc.value.code == 2
