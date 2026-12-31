"""Changes since the last release: changes.csv, feed.xml, last_changed. Synthetic."""

import csv
import io
import json
import xml.etree.ElementTree as ET
from datetime import date

import duckdb
import pytest
from test_build import (
    CONTACTS,
    Runner,
    contents,
    dated_page,
    federal,
    opportunity,
    page,
    quote,
    rule,
    state,
)

from cmprp.changes import Tables, find_changes, to_csv, to_feed
from cmprp.schema import create_tables

FIRST, SECOND = "2026-01-05", "2026-01-12"
HEADER = (
    "release_date,table,change,state_abb,opportunity_id,requirement_id,"
    "title,field,old_value,new_value"
)
ATOM = "{http://www.w3.org/2005/Atom}"
NOTHING = {"new": 0, "removed": 0, "closed": 0, "modified": 0}


@pytest.fixture
def runner(tmp_path, capsys) -> Runner:
    return Runner(tmp_path, capsys)


def releases(runner, before: list[dict], after: list[dict]) -> dict:
    """Build two releases in a row. Returns the summary of the second."""
    runner.ok(*before)
    runner.next_release(SECOND)
    return runner.ok(*after)


def one(*opps, rules=()) -> list[dict]:
    return [state(page(opps=opps, rules=rules))]


def short(runner) -> list[tuple]:
    keys = ("table", "change", "title", "field", "old_value", "new_value")
    return [tuple(row[k] for k in keys) for row in runner.csv("changes")]


def modified(field, old, new, title="Example Grant"):
    return ("opportunities", "modified", title, field, old, new)


def entries(runner) -> list[dict]:
    """Every feed entry, after checking what Atom 1.0 requires."""
    feed = ET.fromstring((runner.output / "feed.xml").read_bytes())
    assert feed.tag == f"{ATOM}feed"
    assert feed.findtext(f"{ATOM}author/{ATOM}name") == "CMPRP open dataset"
    found = []
    for item in (feed, *feed.findall(f"{ATOM}entry")):
        for tag in ("id", "title", "updated"):
            assert len(item.findall(f"{ATOM}{tag}")) == 1
        assert item.findtext(f"{ATOM}id").startswith("urn:uuid:")
        assert item.findtext(f"{ATOM}updated") == f"{runner.release}T00:00:00Z"
        assert item.findtext(f"{ATOM}title").strip()
        link = item.find(f"{ATOM}link")
        found.append(
            {tag: item.findtext(f"{ATOM}{tag}") for tag in ("id", "title", "content")}
            | {"link": None if link is None else link.get("href")}
        )
    assert len({entry["id"] for entry in found}) == len(found)
    assert all(entry["content"] for entry in found[1:])
    return found[1:]


def changed_days(runner) -> dict[str, str]:
    return {r["title"]: str(r["last_changed"]) for r in runner.rows("opportunities")}


# Grants


def test_new_and_removed_grant(runner):
    fans, vaccines = opportunity("Fans"), opportunity("Vaccines")
    keep = opportunity("Staff Training Grant")
    # On another page: alone on the same one, it would be the renamed grant.
    after = [state(page(opps=[keep]), page(2, opps=[vaccines]))]
    summary = releases(runner, one(keep, fans), after)
    assert short(runner) == [
        ("opportunities", "removed", "Fans", "", "", ""),
        ("opportunities", "new", "Vaccines", "", "", ""),
    ]
    assert summary["changes"] == NOTHING | {"new": 1, "removed": 1}
    assert [(e["title"], e["content"], e["link"]) for e in entries(runner)] == [
        (
            "State KY: Fans (removed)",
            "In the last release, but not in this one.",
            "https://example.org/page1",
        ),
        (
            "State KY: Vaccines (new)",
            "Not in the last release.",
            "https://example.org/page2",
        ),
    ]
    assert changed_days(runner) == {"Staff Training Grant": FIRST, "Vaccines": SECOND}


def test_state_without_a_file_has_its_grants_removed(runner):
    other = state(page(), abb="TN")
    runner.ok(*one(opportunity()), other)
    (runner.input / "KY.json").unlink()
    runner.next_release(SECOND)
    runner.ok(other)
    assert short(runner) == [("opportunities", "removed", "Example Grant", "", "", "")]
    assert entries(runner)[0]["title"] == "State KY: Example Grant (removed)"


def test_two_fields_changed_at_once(runner):
    after = opportunity(funding_max=75000.5, administering_agency=None)
    summary = releases(runner, one(opportunity()), one(after))
    assert short(runner) == [
        modified("administering_agency", "Example Agency", ""),
        modified("funding_max", "50000.00", "75000.50"),
    ]
    assert summary["changes"] == NOTHING | {"modified": 2}
    (entry,) = entries(runner)
    assert entry["title"] == "State KY: Example Grant (modified)"
    assert entry["content"] == (
        "administering_agency: Example Agency → (empty)\n"
        "funding_max: 50000.00 → 75000.50"
    )
    assert entry["link"] == "https://example.org/page1"
    assert changed_days(runner) == {"Example Grant": SECOND}
    row = runner.csv("changes")[0]
    assert (row["release_date"], row["state_abb"]) == (SECOND, "KY")
    assert row["opportunity_id"] == runner.rows("opportunities")[0]["opportunity_id"]
    assert row["requirement_id"] == ""


def test_applicants_in_another_order_are_no_change(runner):
    after = opportunity(eligible_applicants=["nonprofit", "nursing_facility"])
    summary = releases(runner, one(opportunity()), one(after))
    assert summary["changes"] == NOTHING
    assert changed_days(runner) == {"Example Grant": FIRST}


def test_changed_applicants_are_joined(runner):
    after = opportunity(eligible_applicants=["qio", "nonprofit"])
    releases(runner, one(opportunity()), one(after))
    before = "nonprofit|nursing_facility"
    assert short(runner) == [modified("eligible_applicants", before, "nonprofit|qio")]


def test_reworded_title_with_the_same_id(runner):
    old, new = "Staff Training Grant", "Nursing Home Staff Training Grant"
    releases(runner, one(opportunity(old)), one(opportunity(new)))
    assert short(runner) == [modified("title", old, new, title=new)]
    assert entries(runner)[0]["title"] == f"State KY: {new} (modified)"


def test_every_other_column_is_compared():
    ignored = {
        "opportunity_id",
        "state_abb",
        "state_name",
        "first_seen",
        "last_checked",
        "last_changed",
        "extracted_by",
        "review_status",
    }
    with duckdb.connect() as conn:
        create_tables(conn)
        columns = conn.table("opportunities").columns
    old, new = (
        Tables({"a": dict.fromkeys(columns, value) | {"state_abb": "KY"}}, {}, {})
        for value in ("old", "new")
    )
    fields = [change.field for change in find_changes(old, new, date(2026, 1, 12))]
    assert ignored < set(columns)
    assert fields == sorted(set(columns) - ignored)


# Status and dates


CLOSING = [quote("close_date", "January 10, 2026", grants=[0])]


def test_status_changed_only_by_the_date_in_a_failed_state(runner):
    source = dated_page([opportunity()], CLOSING)
    kept = state(source, fetch_status="failed")
    summary = releases(runner, [state(source)], [kept])
    assert short(runner) == [
        ("opportunities", "closed", "Example Grant", "status", "open", "closed")
    ]
    assert summary["changes"] == NOTHING | {"closed": 1}
    (entry,) = entries(runner)
    assert entry["title"] == "State KY: Example Grant (closed)"
    assert entry["content"] == "status: open → closed"
    assert changed_days(runner) == {"Example Grant": SECOND}
    # Already closed: the next release has nothing to say.
    runner.next_release("2026-01-19")
    assert runner.ok(kept)["changes"] == NOTHING
    assert changed_days(runner) == {"Example Grant": SECOND}


def test_failed_state_with_kept_rows_has_no_changes(runner):
    before = one(opportunity(), rules=[rule(grants=[0])])
    after = [before[0] | {"fetch_status": "failed", "last_checked": "2025-12-01"}]
    assert releases(runner, before, after)["changes"] == NOTHING
    assert entries(runner) == []


def test_closed_grant_with_another_change(runner):
    before = state(dated_page([opportunity()], CLOSING))
    after = state(dated_page([opportunity(funding_max=1)], CLOSING))
    releases(runner, [before], [after])
    assert [row[1:4:2] for row in short(runner)] == [
        ("closed", "status"),
        ("modified", "funding_max"),
    ]
    assert entries(runner)[0]["title"] == "State KY: Example Grant (closed, modified)"


def test_new_grant_that_is_already_closed_is_new(runner):
    after = state(dated_page([opportunity()], CLOSING))
    releases(runner, [state(page())], [after])
    assert runner.rows("opportunities")[0]["status"] == "closed"
    assert short(runner) == [("opportunities", "new", "Example Grant", "", "", "")]


def test_reopened_grant_and_iso_dates(runner):
    later = [quote("close_date", "March 1, 2026", grants=[0])]
    before = state(dated_page([opportunity()], CLOSING))
    after = state(dated_page([opportunity()], later))
    runner.release = "2026-01-11"
    releases(runner, [before], [after])
    assert short(runner) == [
        modified("close_date", "2026-01-10", "2026-03-01"),
        modified("status", "closed", "open"),
    ]


# Rules


def test_reworded_rule_with_the_same_quote_is_no_change(runner):
    before = one(opportunity(), rules=[rule("First.", grants=[0]), rule("First.")])
    after = one(opportunity(), rules=[rule("Second.", grants=[0]), rule("Second.")])
    assert releases(runner, before, after)["changes"] == NOTHING
    assert entries(runner) == []


def test_changed_quote_and_added_and_removed_rule(runner):
    def rules(text, other):
        return [rule(quote=text, grants=[0]), rule(other, quote=other, grants=[0])]

    before = one(opportunity(), rules=rules("old words", "Going."))
    after = one(opportunity(), rules=rules("new words", "Coming."))
    summary = releases(runner, before, after)
    name = "Example Grant"
    changed = ("evidence_quote", "", "new words")
    assert short(runner) == [
        ("requirements", "modified", name, *changed),
        ("requirements", "new", name, "", "", ""),
        ("requirements", "removed", name, "", "", ""),
    ]
    assert summary["changes"] == {"new": 1, "removed": 1, "closed": 0, "modified": 1}
    ids = {r["requirement"]: r["requirement_id"] for r in runner.rows("requirements")}
    listed = [r["requirement_id"] for r in runner.csv("changes")]
    assert listed[:2] == [ids["Include a budget."], ids["Coming."]]
    (entry,) = entries(runner)
    assert entry["title"] == "State KY: Example Grant (rules changed)"
    assert entry["content"] == "Rules: 1 new, 1 removed, 1 modified."
    for name in ("changes.csv", "feed.xml"):
        assert "old words" not in (runner.output / name).read_text()
    assert changed_days(runner) == {"Example Grant": FIRST}


def test_rules_of_a_new_or_removed_grant_get_no_row(runner):
    before = one(opportunity("Fans"), rules=[rule(grants=[0])])
    after = [state(page(2, opps=[opportunity("Vaccines")], rules=[rule(grants=[0])]))]
    releases(runner, before, after)
    assert [row[:3] for row in short(runner)] == [
        ("opportunities", "removed", "Fans"),
        ("opportunities", "new", "Vaccines"),
    ]


def test_rules_without_a_grant_share_one_entry_per_state(runner):
    runner.ok(state(page()), federal(page(9)))
    runner.next_release(SECOND)
    runner.ok(
        state(page(rules=[rule("A.", quote="a"), rule("B.", quote="b")])),
        federal(page(9, rules=[rule()])),
    )
    rows = runner.csv("changes")
    assert [(r["state_abb"], r["title"], r["opportunity_id"]) for r in rows] == [
        ("KY", "", ""),
        ("KY", "", ""),
        ("US", "", ""),
    ]
    assert [(e["title"], e["content"], e["link"]) for e in entries(runner)] == [
        (
            "State KY: Rules not tied to one grant (rules changed)",
            "Rules: 2 new.",
            "https://example.org/page1",
        ),
        (
            "Federal: Rules not tied to one grant (rules changed)",
            "Rules: 1 new.",
            "https://example.org/page9",
        ),
    ]


# Releases


def test_first_release(runner):
    summary = runner.ok(*one(opportunity(), rules=[rule()]))
    assert (runner.output / "changes.csv").read_text() == HEADER + "\n"
    assert summary["changes"] == NOTHING
    (entry,) = entries(runner)
    assert entry["title"] == "First release"
    assert changed_days(runner) == {"Example Grant": FIRST}


def test_no_changes(runner):
    before = one(opportunity(), rules=[rule()])
    source = before[0]["pages"][0] | {"extracted_by": "example/model-2"}
    after = [state(source, last_checked=SECOND)]
    assert releases(runner, before, after)["changes"] == NOTHING
    assert (runner.output / "changes.csv").read_text() == HEADER + "\n"
    assert entries(runner) == []
    assert changed_days(runner) == {"Example Grant": FIRST}


def test_last_release_without_last_changed(runner):
    runner.ok(*one(opportunity()))
    runner.next_release(SECOND)
    path = str(runner.previous / "opportunities.parquet")
    with duckdb.connect() as conn:
        conn.execute("CREATE TABLE old AS FROM read_parquet(?)", [path])
        blank = conn.sql("SELECT * REPLACE (NULL::DATE AS last_changed) FROM old")
        blank.write_parquet(path)
    assert runner.ok(*one(opportunity()))["changes"] == NOTHING
    assert changed_days(runner) == {"Example Grant": SECOND}


def test_entry_id_is_stable_for_one_grant_and_release(runner):
    runner.ok(*one(opportunity()))
    runner.next_release(SECOND)
    ids = []
    for amount in (1, 2):
        runner.ok(*one(opportunity(funding_max=amount)))
        ids.append(entries(runner)[0]["id"])
    runner.next_release("2026-01-19")
    runner.ok(*one(opportunity(funding_max=3)))
    ids.append(entries(runner)[0]["id"])
    assert ids[0] == ids[1] != ids[2]


# Awkward text


AWKWARD = 'A, "b" & <c>\r\nd\re \x0b\x1f\ufffe | é 😀'
READABLE = 'A, "b" & <c>\nd\ne \ufffd\ufffd\ufffd | é 😀'  # XML turns \r into \n


def test_awkward_text_gives_valid_csv_and_xml(runner):
    source = page(opps=[opportunity(AWKWARD, administering_agency=AWKWARD)])
    source["source_url"] = 'https://example.org/a b?x=1&y=<é>"%20#top'
    releases(runner, one(opportunity(AWKWARD)), [state(source, state_name=AWKWARD)])
    text = (runner.output / "changes.csv").read_bytes().decode()
    row, moved = csv.DictReader(io.StringIO(text, newline=""))
    assert (row["title"], row["new_value"]) == (AWKWARD, AWKWARD)
    assert moved["new_value"] == source["source_url"]
    (entry,) = entries(runner)
    assert entry["title"] == f"{READABLE}: {READABLE} (modified)"
    assert f"administering_agency: Example Agency → {READABLE}\n" in entry["content"]
    assert entry["link"] == "https://example.org/a%20b?x=1&y=%3C%C3%A9%3E%22%20#top"


@pytest.mark.parametrize("start", "=+-@")
def test_formula_characters_are_written_as_they_are(runner, start):
    value = f"{start}1+1"
    after = opportunity(application_contact=value)
    releases(runner, one(opportunity()), one(after))
    assert short(runner)[0][-1] == value
    assert f",{value}\n" in (runner.output / "changes.csv").read_text()


# Order, repeatability and privacy


def test_rows_are_sorted_and_bytes_repeat(runner):
    def records(amount, words):
        grants = [opportunity(t, funding_max=amount) for t in ("Zeta", "Alpha")]
        rules = [rule(f"R{i}", quote=f"{words}{i}", grants=[1]) for i in range(4)]
        source = page(opps=grants, rules=[*rules, rule(quote=words)])
        return [state(source, abb=abb) for abb in ("TN", "KY")]

    summary = releases(runner, records(1, "a"), records(2, "b"))
    rows = runner.csv("changes")
    assert len(rows) == summary["changes"]["modified"] == 14
    order = ("state_abb", "title", "table", "change", "requirement_id", "field")
    keys = [tuple(r[k] for k in order) for r in rows]
    assert keys == sorted(keys)
    first = contents(runner.output)
    runner.output = runner.output.with_name("again")
    runner.ok(*records(2, "b"))
    assert contents(runner.output) == first


def test_row_order_of_the_tables_does_not_matter():
    def tables(amount, keys):
        same = {
            "state_abb": "KY",
            "title": "Same",
            "funding_max": amount,
            "source_url": "https://example.org",
        }
        return Tables({key: same for key in keys}, {}, {"KY": "State KY"})

    day, found = date(2026, 1, 12), []
    for keys in ("abc", "cab"):
        old, new = tables(1, keys), tables(2, keys)
        changes = find_changes(old, new, day)
        found.append((to_csv(changes), to_feed(old, new, changes, day)))
    assert found[0] == found[1]
    assert found[0][1].count("<entry>") == 3


def test_contacts_of_a_state_are_never_compared(runner):
    before, after = (
        [state(page(agency=word, **{name: f"{word} {name}" for name in CONTACTS}))]
        for word in ("old", "new")
    )
    assert releases(runner, before, after)["changes"] == NOTHING
    assert (runner.output / "changes.csv").read_text() == HEADER + "\n"
    assert entries(runner) == []


@pytest.mark.parametrize(
    ("new", "line"),
    [
        ("office@example.org", "application_contact: changed to office@example.org"),
        (None, "application_contact: removed"),
    ],
)
def test_old_application_contact_is_never_repeated(runner, new, line):
    before = opportunity(application_contact="wrong@example.org")
    after = opportunity(application_contact=new)
    summary = releases(runner, one(before), one(after))
    assert short(runner) == [modified("application_contact", "", new or "")]
    assert summary["changes"] == NOTHING | {"modified": 1}
    assert entries(runner)[0]["content"] == line
    assert changed_days(runner) == {"Example Grant": SECOND}
    for name in ("changes.csv", "feed.xml"):
        assert "wrong@example.org" not in (runner.output / name).read_text()


def test_summary_has_no_titles_or_values(runner):
    runner.ok(*one(opportunity("Secret Grant")))
    runner.next_release(SECOND)
    runner.write(*one(opportunity("Secret Grant", administering_agency="Secret")))
    code, out, err = runner.run()
    assert (code, err) == (0, "")
    assert json.loads(out)["changes"] == NOTHING | {"modified": 1}
    assert "Secret" not in out
