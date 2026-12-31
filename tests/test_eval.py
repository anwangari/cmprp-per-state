import copy
import hashlib
import json
import re
from html import unescape
from io import BytesIO
from itertools import combinations
from pathlib import Path
from urllib.parse import unquote

import pytest
from jsonschema import Draft202012Validator
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject, StreamObject

from cmprp.cli import main
from cmprp.eval import _same_passage, quote_in_text, score_state
from cmprp.fetch.text import decode_html, html_to_text, pdf_to_text
from cmprp.schema import load_extraction_schema

SELECTED = ["AZ", "IL", "IN", "KY", "MO", "OH", "TN", "VA", "WV"]
STATES_DIR = Path(__file__).parent / "fixtures" / "states"

TEXT = (
    "Awards of up to $50,000 per project.\n"
    "Letter of support required.\n"
    "Send applications to cmp-grants@example.org by email.\n"
    "Contact the office at cmp-office@example.org or 555-0100."
)


def quoted(field: str, quote: str, *grants: int) -> dict:
    return {"field": field, "quote": quote, "opportunity_indexes": list(grants)}


OPP_A = {
    "title": "Synthetic Quality Grant",
    "administering_agency": "Example Department of Health",
    "eligible_applicants": ["nursing_facility", "nonprofit"],
    "intake_type": "rolling",
    "funding_min": 0,
    "funding_max": 50000,
    "funding_basis": "project",
    "application_method": "email",
    "application_contact": "cmp-grants@example.org",
}
OPP_B = {
    "title": "Synthetic Council Grant",
    "administering_agency": None,
    "eligible_applicants": None,
    "intake_type": None,
    "funding_min": None,
    "funding_max": None,
    "funding_basis": None,
    "application_method": None,
    "application_contact": None,
}
EXPECTED = {
    "opportunities": [OPP_A, OPP_B],
    "requirements": [
        {
            "kind": "required_document",
            "requirement": "Letter of support required.",
            "evidence_quote": "Letter of support required.",
            "opportunity_indexes": [0],
        }
    ],
    "state": {
        "agency": "Example Department of Health",
        "contact_email": "cmp-office@example.org",
        "contact_phone": "555-0100",
        "mailing_address": None,
        "contact_page_url": None,
    },
    "evidence": [
        quoted("funding_max", "Awards of up to $50,000", 0),
        quoted("application_contact", "Send applications to cmp-grants@example.org", 0),
        quoted("contact_email", "cmp-office@example.org"),
        quoted("funding_min", "Awards of up to $50,000", 0),
        quoted("contact_phone", "555-0100"),
    ],
    "federal_caps": [],
}


def save_page(d, text):
    (d / "text.txt").write_text(text)
    (d / "page.html").write_text(text)
    (d / "meta.json").write_text(
        json.dumps(
            {
                "method": "http",
                "sha256": hashlib.sha256(text.encode()).hexdigest(),
                "url": "https://example.org",
                "final_url": "https://example.org",
                "fetched_at": "2026-01-01T00:00:00Z",
            }
        )
    )


def make_fixtures(root: Path, approved: bool = True, state: str = "XX") -> Path:
    d = root / "fx" / state
    d.mkdir(parents=True)
    save_page(d, TEXT)
    (d / "expected.json").write_text(
        json.dumps({"approved": approved, "expected": EXPECTED})
    )
    return root / "fx"


def make_preds(root: Path, pred: dict | None = None, state: str = "XX") -> Path:
    d = root / "preds"
    d.mkdir(exist_ok=True)
    (d / f"{state}.json").write_text(json.dumps(EXPECTED if pred is None else pred))
    return d


def run(tmp_path, capsys, *extra, fixtures=None, preds=None):
    fixtures = fixtures or tmp_path / "fx"
    preds = preds or tmp_path / "preds"
    code = main(
        ["eval", "--predictions", str(preds), "--fixtures", str(fixtures), *extra]
    )
    out = capsys.readouterr().out
    return code, out


def report_of(tmp_path, capsys, *extra):
    rp = tmp_path / "report.json"
    code, out = run(tmp_path, capsys, "--report", str(rp), *extra)
    return code, out, json.loads(rp.read_text())


def test_quote_in_text_collapses_whitespace():
    assert quote_in_text("up to  $50,000\nper", "Awards of up to $50,000 per project")
    assert not quote_in_text("up to $60,000", "Awards of up to $50,000")
    assert not quote_in_text("", "anything")


def test_perfect_predictions_score_one(tmp_path, capsys):
    make_fixtures(tmp_path)
    make_preds(tmp_path)
    code, out, rep = report_of(tmp_path, capsys)
    assert code == 0
    assert rep["overall"]["score"] == 1.0
    assert out.strip().splitlines()[-1].startswith("eval: 1.0000 (1 states, ")


def test_all_null_scores_zero_on_stated_fields_and_one_on_null(tmp_path, capsys):
    make_fixtures(tmp_path)
    nulls = copy.deepcopy(EXPECTED)
    for o in nulls["opportunities"]:
        for k in o:
            if k != "title":
                o[k] = None
    nulls["state"] = dict.fromkeys(nulls["state"])
    nulls["evidence"] = []
    nulls["requirements"] = []
    make_preds(tmp_path, nulls)
    _, _, rep = report_of(tmp_path, capsys)
    f = rep["fields"]
    assert f["funding_max"]["score"] == 0.5  # stated slot 0, null slot 1
    assert f["application_contact"]["score"] == 0.5
    assert f["contact_email"]["score"] == 0.0
    assert f["mailing_address"]["score"] == 1.0
    assert f["contact_page_url"]["score"] == 1.0
    assert f["funding_min"]["score"] == 0.5
    assert 0.0 < rep["overall"]["score"] < 1.0


def test_one_wrong_field_lowers_only_that_field(tmp_path, capsys):
    make_fixtures(tmp_path)
    pred = copy.deepcopy(EXPECTED)
    pred["opportunities"][0]["funding_max"] = 40000
    make_preds(tmp_path, pred)
    _, _, rep = report_of(tmp_path, capsys)
    for name, f in rep["fields"].items():
        assert (f["score"] < 1.0) == (name == "funding_max"), name
    assert "Synthetic Quality Grant::funding_max" in rep["states"]["XX"]["wrong"]


def test_extra_opportunity_is_an_error(tmp_path, capsys):
    make_fixtures(tmp_path)
    pred = copy.deepcopy(EXPECTED)
    pred["opportunities"].append({**OPP_B, "title": "Invented Grant"})
    make_preds(tmp_path, pred)
    _, _, rep = report_of(tmp_path, capsys)
    assert rep["states"]["XX"]["extra"] == 1
    assert rep["states"]["XX"]["missing"] == 0
    assert rep["overall"]["score"] < 1.0


def test_missing_opportunity_is_an_error(tmp_path, capsys):
    make_fixtures(tmp_path)
    pred = copy.deepcopy(EXPECTED)
    pred["opportunities"].pop()
    make_preds(tmp_path, pred)
    _, _, rep = report_of(tmp_path, capsys)
    assert rep["states"]["XX"]["missing"] == 1
    assert rep["states"]["XX"]["extra"] == 0
    assert rep["overall"]["score"] < 1.0


def test_duplicate_normalized_title_counts_as_extra(tmp_path, capsys):
    make_fixtures(tmp_path)
    pred = copy.deepcopy(EXPECTED)
    pred["opportunities"].append({**OPP_A, "title": OPP_A["title"].upper()})
    make_preds(tmp_path, pred)
    _, _, rep = report_of(tmp_path, capsys)
    assert rep["overall"]["extra"] == 1
    assert rep["overall"]["score"] < 1


def test_requirement_kind_scores_separately(tmp_path, capsys):
    make_fixtures(tmp_path)
    pred = copy.deepcopy(EXPECTED)
    pred["requirements"][0]["kind"] = "other"
    make_preds(tmp_path, pred)
    _, _, rep = report_of(tmp_path, capsys)
    assert rep["fields"]["requirements"]["score"] == 1
    assert rep["fields"]["kind"]["score"] == 0


def test_date_evidence_must_match_snapshot(tmp_path, capsys):
    state_dir = make_fixtures(tmp_path) / "XX"
    quote = "Applications close May 1."
    save_page(state_dir, TEXT + "\n" + quote)
    path = state_dir / "expected.json"
    doc = json.loads(path.read_text())
    doc["expected"]["evidence"].append(quoted("close_date", quote, 0))
    path.write_text(json.dumps(doc))
    pred = doc["expected"]
    make_preds(tmp_path, pred)
    _, _, rep = report_of(tmp_path, capsys)
    assert rep["fields"]["close_date"]["score"] == 1
    pred["evidence"][-1]["quote"] = "May 1"
    make_preds(tmp_path, pred)
    assert report_of(tmp_path, capsys)[2]["fields"]["close_date"]["score"] == 1
    pred["evidence"][-1]["quote"] = "Applications close June 1."
    make_preds(tmp_path, pred)
    _, _, rep = report_of(tmp_path, capsys)
    assert rep["fields"]["close_date"]["score"] == 0
    assert rep["states"]["XX"]["unverified_quote"] == ["close_date"]


def test_title_matching_is_normalized(tmp_path, capsys):
    make_fixtures(tmp_path)
    pred = copy.deepcopy(EXPECTED)
    pred["opportunities"][0]["title"] = "  synthetic   QUALITY grant. "
    make_preds(tmp_path, pred)
    _, _, rep = report_of(tmp_path, capsys)
    assert rep["overall"]["score"] == 1.0


def test_amount_without_verified_quote_scores_zero(tmp_path, capsys):
    make_fixtures(tmp_path)
    pred = copy.deepcopy(EXPECTED)
    pred["evidence"][0]["quote"] = "Awards of up to $50,000 for everyone"  # not on page
    make_preds(tmp_path, pred)
    _, _, rep = report_of(tmp_path, capsys)
    assert rep["fields"]["funding_max"]["score"] == 0.5  # stated slot 0, null slot 1
    assert "Synthetic Quality Grant::funding_max" in rep["states"]["XX"]["wrong"]
    assert rep["states"]["XX"]["unverified_quote"] == ["funding_max"]
    assert rep["fields"]["funding_max"]["unverified_quote"] == 1


def test_amount_with_no_evidence_entry_is_unverified(tmp_path, capsys):
    make_fixtures(tmp_path)
    pred = copy.deepcopy(EXPECTED)
    pred["evidence"] = [e for e in pred["evidence"] if e["field"] != "contact_phone"]
    make_preds(tmp_path, pred)
    _, _, rep = report_of(tmp_path, capsys)
    assert rep["fields"]["contact_phone"]["score"] == 0.0
    assert "contact_phone" in rep["states"]["XX"]["unverified_quote"]


def test_unapproved_fixture_refused_and_baseline_blocked(tmp_path, capsys):
    make_fixtures(tmp_path, approved=False)
    make_preds(tmp_path)
    code, out = run(tmp_path, capsys)
    assert code == 0
    assert "refused unapproved: XX" in out
    assert out.strip().splitlines()[-1] == "eval: 0.0000 (0 states, 0 fields)"
    code, out = run(tmp_path, capsys, "--write-baseline")
    assert code != 0
    assert not (tmp_path / "fx" / "baseline.json").exists()


def test_baseline_written_when_all_approved(tmp_path, capsys):
    for st in SELECTED:
        make_fixtures(tmp_path, state=st)
        make_preds(tmp_path, state=st)
    code, _ = run(tmp_path, capsys, "--write-baseline")
    assert code == 0
    base = json.loads((tmp_path / "fx" / "baseline.json").read_text())
    assert base["overall"] == 1.0
    assert base["states"] == dict.fromkeys(SELECTED, 1.0)
    assert base["scorer_version"]
    assert [f["state"] for f in base["fixtures"]] == SELECTED
    assert len(base["fixtures"][0]["expected_sha256"]) == 64


def test_same_input_is_byte_identical(tmp_path, capsys):
    make_fixtures(tmp_path)
    pred = copy.deepcopy(EXPECTED)
    pred["opportunities"][0]["funding_max"] = 1
    make_preds(tmp_path, pred)
    rp = tmp_path / "r.json"
    _, out1 = run(tmp_path, capsys, "--report", str(rp))
    b1 = rp.read_bytes()
    _, out2 = run(tmp_path, capsys, "--report", str(rp))
    assert b1 == rp.read_bytes()
    assert out1 == out2
    assert list(json.loads(b1)) == sorted(json.loads(b1))


def test_missing_prediction_file_scores_zero(tmp_path, capsys):
    make_fixtures(tmp_path)
    (tmp_path / "preds").mkdir()
    _, _, rep = report_of(tmp_path, capsys)
    assert rep["states"]["XX"]["score"] == 0.0
    assert rep["states"]["XX"]["missing_prediction"] is True


def test_invalid_prediction_scores_zero(tmp_path, capsys):
    make_fixtures(tmp_path)
    make_preds(tmp_path, {"opportunities": "nope"})
    _, _, rep = report_of(tmp_path, capsys)
    assert rep["states"]["XX"]["score"] == 0.0
    assert rep["states"]["XX"]["invalid_prediction"] is True


def test_malformed_prediction_scores_zero(tmp_path, capsys):
    make_fixtures(tmp_path)
    (make_preds(tmp_path) / "XX.json").write_text("{")
    _, _, rep = report_of(tmp_path, capsys)
    assert rep["states"]["XX"]["invalid_prediction"] is True
    assert rep["states"]["XX"]["score"] == 0


def test_eval_without_predictions_exits_2(capsys):
    with pytest.raises(SystemExit) as e:
        main(["eval"])
    assert e.value.code == 2
    assert "--predictions" in capsys.readouterr().err


def test_help_lists_all_subcommands(capsys):
    with pytest.raises(SystemExit):
        main(["--help"])
    out = capsys.readouterr().out
    for name in ("fetch", "extract", "build", "gate", "release", "eval"):
        assert name in out


@pytest.mark.parametrize(
    "field", ["funding_min", "funding_max", "application_contact", "contact_email"]
)
def test_unrelated_real_quote_fails(field):
    exp, text = EXPECTED, TEXT
    pred = copy.deepcopy(exp)
    for e in pred["evidence"]:
        if e["field"] == field:
            e["quote"] = "Letter of support required."
    assert score_state(exp, pred, text)[0].unverified == [field]


@pytest.mark.parametrize("field", ["funding_max", "application_contact"])
def test_evidence_used_once_per_field(field):
    exp = copy.deepcopy(EXPECTED)
    exp["opportunities"][1][field] = OPP_A[field]
    pred = copy.deepcopy(exp)
    shared = next(e for e in exp["evidence"] if e["field"] == field)
    exp["evidence"].append({**shared, "opportunity_indexes": [1]})
    assert score_state(exp, pred, TEXT)[0].earned[field] == 1
    assert score_state(exp, exp, TEXT)[0].earned[field] == 2


@pytest.mark.parametrize(
    "quote",
    ["Letter of support", "Made up", "Send applications to cmp-grants@example.org"],
)
def test_requirement_needs_supporting_quote(quote):
    pred = copy.deepcopy(EXPECTED)
    pred["requirements"][0]["evidence_quote"] = quote
    tally = score_state(EXPECTED, pred, TEXT)[0]
    assert tally.earned["requirements"] == 0
    assert tally.unverified == ["requirements"]


def test_invented_federal_cap():
    exp, text = EXPECTED, TEXT
    pred = copy.deepcopy(exp)
    pred["federal_caps"].append(
        {
            "category": "Other",
            "cap_per_facility_per_year": 999999,
            "multi_year_max": None,
            "max_duration_months": None,
        }
    )
    assert score_state(exp, pred, text)[0].earned["federal_caps"] == 0


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
def test_report_cannot_overwrite_baseline(tmp_path, capsys, alias):
    fx = make_fixtures(tmp_path, approved=False)
    base = fx / "baseline.json"
    base.write_text("original")
    report = tmp_path / "alias.json"
    if alias == "symlink":
        report.symlink_to(base)
    elif alias == "hardlink":
        report.hardlink_to(base)
    else:
        report = base
    assert run(tmp_path, capsys, "--report", str(report))[0] != 0
    assert base.read_text() == "original"


@pytest.mark.parametrize("missing", ["expected.json", "text.txt", "all"])
def test_incomplete_set_blocks_baseline(tmp_path, capsys, missing):
    fx = make_fixtures(tmp_path)
    if missing == "all":
        fx = tmp_path / "empty"
        fx.mkdir()
    else:
        make_fixtures(tmp_path, state="YY")
        (fx / "YY" / missing).unlink()
    make_preds(tmp_path)
    assert run(tmp_path, capsys, "--write-baseline", fixtures=fx)[0] != 0
    assert not (fx / "baseline.json").exists()


@pytest.mark.parametrize(
    "gap", ["missing", "pending", "failure", "hash", "raw", "invalid", "empty"]
)
def test_baseline_preserved(tmp_path, capsys, gap):
    fx = tmp_path / "fx"
    fx.mkdir()
    for st in SELECTED:
        if gap == "empty" or (st == "KY" and gap == "missing"):
            continue
        make_fixtures(
            tmp_path, state=st, approved=not (gap == "pending" and st == "KY")
        )
        make_preds(tmp_path, state=st)
    d = fx / "KY"
    if gap == "failure":
        (d / "meta.json").write_text('{"fetch_error":"connect"}')
    if gap == "hash":
        (d / "text.txt").write_text("changed")
    if gap == "raw":
        (d / "page.html").unlink()
    if gap == "invalid":
        (d / "expected.json").write_text('{"approved":true,"expected":{}}')
    base = fx / "baseline.json"
    base.write_text("keep")
    code, out = run(tmp_path, capsys, "--write-baseline")
    assert code and base.read_text() == "keep"
    if gap not in {"empty", "missing"}:
        assert "8 states" in out
        assert (
            "refused unapproved: KY" if gap == "pending" else "refused incomplete: KY"
        ) in out


def test_zero_minimum_and_unrelated_amount():
    pred = copy.deepcopy(EXPECTED)
    for e in pred["evidence"]:
        if e["field"].startswith("funding_"):
            e["quote"] = "Historical spending $50,000 in 2020."
    tally = score_state(EXPECTED, pred, TEXT + " Historical spending $50,000 in 2020.")[
        0
    ]
    assert set(tally.unverified) == {"funding_min", "funding_max"}


def test_requirement_matching():
    pred = copy.deepcopy(EXPECTED)
    req = pred["requirements"][0]
    req["requirement"] = " LETTER  of support required!"
    req["evidence_quote"] = "Letter of support required. Send applications"
    assert score_state(EXPECTED, pred, TEXT)[0].earned["requirements"] == 1
    pred["requirements"].append(req)
    t, extra, missing = score_state(EXPECTED, pred, TEXT)
    assert (t.total["requirements"], extra, missing) == (2, 1, 0)
    pred["requirements"].clear()
    assert score_state(EXPECTED, pred, TEXT)[2] == 1


def test_recurring_windows():
    exp = copy.deepcopy(EXPECTED)
    exp["opportunities"][0]["intake_type"] = "recurring_windows"
    text = TEXT + " Policy effective May 2."
    for start, end in [("May 2", "May 9"), ("June 3", "June 8"), ("July 4", "July 7")]:
        window = f"Apply {start} through {end}."
        text += " " + window
        for field, q in [
            ("intake_type", window),
            ("open_date", start),
            ("close_date", end),
        ]:
            exp["evidence"].append(quoted(field, q, 0))
    pred = copy.deepcopy(exp)
    pred["evidence"][-2]["quote"] = window
    assert score_state(exp, pred, text)[0].earned["open_date"] == 3
    pred["evidence"][-2]["quote"] = "July 7"
    pred["evidence"][-1]["quote"] = "July 4"
    t = score_state(exp, pred, text)[0]
    assert t.earned["open_date"] == t.earned["close_date"] == 2
    pred = copy.deepcopy(exp)
    pred["evidence"][-8]["quote"] = "Policy effective May 2."
    pred["evidence"].pop()
    t = score_state(exp, pred, text)[0]
    assert sorted(t.unverified) == ["close_date", "open_date"]
    assert t.total["close_date"] == 3 and t.earned["open_date"] == 2


def two_grants() -> tuple[dict, str]:
    """Both grants state the same maximum, deadline and rule, in their own words."""
    exp = copy.deepcopy(EXPECTED)
    exp["opportunities"][1]["funding_max"] = 50000
    exp["requirements"].append({**exp["requirements"][0], "opportunity_indexes": [1]})
    exp["evidence"] += [
        quoted("funding_max", "Councils may ask for $50,000", 1),
        quoted("close_date", "Quality closes May 1", 0),
        quoted("close_date", "Councils close May 1", 1),
    ]
    more = "Councils may ask for $50,000. Quality closes May 1. Councils close May 1."
    return exp, f"{TEXT} {more}"


def test_grant_links_follow_the_matched_grant_not_its_position():
    exp, text = two_grants()
    pred = copy.deepcopy(exp)
    pred["opportunities"].reverse()
    for item in pred["requirements"] + pred["evidence"]:
        item["opportunity_indexes"] = [1 - i for i in item["opportunity_indexes"]]
    tally, extra, missing = score_state(exp, pred, text)
    assert tally.earned == tally.total and not extra and not missing
    pred["opportunities"].reverse()  # every link now names the other grant
    tally = score_state(exp, pred, text)[0]
    assert tally.earned["funding_max"] == tally.earned["close_date"] == 0
    assert tally.earned["requirements"] == 2  # one identical rule on each grant


@pytest.mark.parametrize("indexes", [[1], [], [9], [0, 1], [0, 9], [0, 0]])
def test_rule_on_the_wrong_grant_loses_credit(indexes):
    pred = copy.deepcopy(EXPECTED)
    pred["requirements"][0]["opportunity_indexes"] = indexes
    tally, extra, missing = score_state(EXPECTED, pred, TEXT)
    assert tally.earned["requirements"] == 0 and tally.earned["kind"] == 1
    assert tally.wrong == ["requirement-grant::requirements"]
    assert not tally.unverified and not extra and not missing


def test_general_rule_given_to_a_grant_loses_credit():
    exp = copy.deepcopy(EXPECTED)
    exp["requirements"][0]["opportunity_indexes"] = []
    assert score_state(exp, exp, TEXT)[0].earned["requirements"] == 1
    assert score_state(exp, EXPECTED, TEXT)[0].earned["requirements"] == 0


def test_repeated_rule_is_matched_on_its_own_grant_first():
    exp, text = two_grants()
    pred = copy.deepcopy(exp)
    pred["requirements"].reverse()
    assert score_state(exp, pred, text)[0].earned["requirements"] == 2
    pred["requirements"][1]["opportunity_indexes"] = []
    assert score_state(exp, pred, text)[0].earned["requirements"] == 1


@pytest.mark.parametrize("field", ["funding_max", "application_contact"])
@pytest.mark.parametrize("indexes", [[1], [], [9], [0, 1], [0, 9], [0, 0]])
def test_quote_on_the_wrong_grant_loses_credit(field, indexes):
    pred = copy.deepcopy(EXPECTED)
    for e in pred["evidence"]:
        if e["field"] == field:
            e["opportunity_indexes"] = indexes
    tally = score_state(EXPECTED, pred, TEXT)[0]
    assert tally.unverified == [field]


def test_contact_quote_given_to_a_grant_loses_credit():
    pred = copy.deepcopy(EXPECTED)
    pred["evidence"][2]["opportunity_indexes"] = [0]
    assert score_state(EXPECTED, pred, TEXT)[0].unverified == ["contact_email"]


def test_link_to_an_invented_grant_loses_credit():
    pred = copy.deepcopy(EXPECTED)
    pred["opportunities"].append({**OPP_B, "title": "Invented Grant"})
    pred["requirements"][0]["opportunity_indexes"] = [2]
    pred["evidence"][0]["opportunity_indexes"] = [2]
    tally = score_state(EXPECTED, pred, TEXT)[0]
    assert tally.earned["requirements"] == 0
    assert tally.unverified == ["funding_max"]


def test_date_on_the_wrong_grant_loses_credit():
    exp, text = two_grants()
    pred = copy.deepcopy(exp)
    pred["evidence"][-1]["opportunity_indexes"] = [0]
    tally = score_state(exp, pred, text)[0]
    assert tally.total["close_date"] == 2 and tally.earned["close_date"] == 1


@pytest.mark.parametrize(
    ("field", "quote", "indexes"),
    [
        ("title", "Letter of support", [2]),
        ("title", "Letter of support", [0, 0]),
        ("contact_page_url", "Contact the office", [0]),
    ],
)
def test_answer_with_a_bad_link_is_refused(tmp_path, capsys, field, quote, indexes):
    path = make_fixtures(tmp_path) / "XX/expected.json"
    doc = json.loads(path.read_text())
    doc["expected"]["evidence"].append(quoted(field, quote))
    path.write_text(json.dumps(doc))
    make_preds(tmp_path)
    assert "refused" not in run(tmp_path, capsys)[1]
    doc["expected"]["evidence"][-1]["opportunity_indexes"] = indexes
    path.write_text(json.dumps(doc))
    assert "refused incomplete: XX" in run(tmp_path, capsys)[1]


def shared_answer() -> dict:
    """One rule, amount quote and deadline quote cover both grants."""
    exp = copy.deepcopy(EXPECTED)
    exp["opportunities"][1]["funding_max"] = 50000
    exp["requirements"][0]["opportunity_indexes"] = [0, 1]
    exp["evidence"][0]["opportunity_indexes"] = [0, 1]
    exp["evidence"].append(quoted("close_date", "Closes May 1", 0, 1))
    return exp


def test_shared_quote_supports_the_field_for_each_grant():
    exp, text = shared_answer(), TEXT + " Closes May 1."
    pred = copy.deepcopy(exp)
    pred["opportunities"].reverse()
    pred["requirements"][0]["opportunity_indexes"] = [1, 0]
    for e in pred["evidence"]:
        e["opportunity_indexes"] = [1 - i for i in e["opportunity_indexes"]]
    tally = score_state(exp, pred, text)[0]
    assert tally.earned == tally.total
    assert tally.earned["funding_max"] == 2 and tally.total["close_date"] == 1


@pytest.mark.parametrize("indexes", [[0], [1], []])
def test_partly_right_link_earns_nothing(indexes):
    exp, text = shared_answer(), TEXT + " Closes May 1."
    pred = copy.deepcopy(exp)
    for item in (pred["requirements"][0], pred["evidence"][0], pred["evidence"][-1]):
        item["opportunity_indexes"] = indexes
    tally = score_state(exp, pred, text)[0]
    for field in ("requirements", "funding_max", "close_date"):
        assert tally.earned[field] == 0, field


def saved_pages(st: str) -> list[str]:
    return [p.read_text() for p in (STATES_DIR / st).rglob("text.txt")]


def link_score(st: str, pred: dict) -> tuple[float, float]:
    tally = score_state(saved(st)[0], pred, saved_pages(st))[0]
    others = {f for f in tally.total if f != "evidence_links"}
    assert all(tally.earned[f] == tally.total[f] for f in others)
    return tally.earned["evidence_links"], tally.total["evidence_links"]


@pytest.mark.parametrize("st", SELECTED)
def test_correct_links_score_in_full(st):
    exp, _ = saved(st)
    assert link_score(st, exp) == (len(exp["evidence"]),) * 2


def test_unquoted_field_on_the_wrong_grant_loses_credit():
    pred, _ = saved("TN")
    title = next(e for e in pred["evidence"] if "Air Cleaners" in e["quote"])
    title["opportunity_indexes"] = [0]
    count = len(pred["evidence"])
    assert link_score("TN", pred) == (count - 1, count)


def test_extra_quote_on_the_wrong_grant_loses_credit():
    pred, _ = saved("TN")
    cap = next(e for e in pred["evidence"] if e["field"] == "funding_max")
    count = len(pred["evidence"])
    pred["evidence"].append({**cap, "opportunity_indexes": [0]})
    assert link_score("TN", pred) == (count, count + 1)
    # A shorter version of the quote is judged too.
    pred["evidence"][-1]["quote"] = "A maximum use of $3,000 per facility"
    assert link_score("TN", pred) == (count, count + 1)
    pred["evidence"][-1]["opportunity_indexes"] = [1]
    assert link_score("TN", pred) == (count + 1, count + 1)


def test_repeated_quote_uses_each_reference_once():
    pred, _ = saved("WV")
    methods = [e for e in pred["evidence"] if e["field"] == "application_method"]
    assert len(methods) == 3 and len({e["quote"] for e in methods}) == 1
    count = len(pred["evidence"])
    methods[2]["opportunity_indexes"] = [0]
    assert link_score("WV", pred) == (count - 1, count)


def test_quote_from_another_passage_is_not_judged():
    pred, _ = saved("TN")
    count = len(pred["evidence"])
    other = "Nursing homes, stakeholders, and other organizations are encouraged"
    assert any(quote_in_text(other, page) for page in saved_pages("TN"))
    pred["evidence"].append(quoted("eligible_applicants", other, 0))
    assert link_score("TN", pred) == (count, count)


@pytest.mark.parametrize(
    ("field", "quote"),
    [
        (
            "funding_max",
            "$3,000 per facility including shipping costs may be requested. Please see",
        ),
        (
            "title",
            "Fans and Portable Air Cleaners Application Through the In-Person",
        ),
    ],
)
def test_partly_overlapping_quote_is_judged(field, quote):
    pred, _ = saved("TN")
    count = len(pred["evidence"])
    pred["evidence"].append(quoted(field, quote, 0))
    assert link_score("TN", pred) == (count, count + 1)
    pred["evidence"][-1]["opportunity_indexes"] = [1]
    assert link_score("TN", pred) == (count + 1, count + 1)


def test_neighbouring_quote_is_not_judged():
    pred, _ = saved("TN")
    count = len(pred["evidence"])
    quote = "may be requested. Please see application for allowable and prohibited uses"
    pred["evidence"].append(quoted("funding_max", quote, 0))
    assert link_score("TN", pred) == (count, count)


@pytest.mark.parametrize(
    ("page", "a", "b", "same"),
    [
        ("abcdefgh", "abcd", "cdef", True),  # exactly half
        ("abcdefgh", "abcd", "defg", False),
        ("abcdefgh", "abcdefgh", "gh", True),
        ("ab cd ab ef", "ab", "ab ef", True),  # second occurrence
        ("ab cd", "ab", "cd", False),
        ("aaab", "aa", "aab", True),  # occurrences overlap each other
    ],
)
def test_same_passage(page, a, b, same):
    assert _same_passage(a, b, ["other", page]) is same
    assert _same_passage(b, a, ["other", page]) is same


def shifted(quote: str, pages: list[str]) -> set[str]:
    """The quote, and versions that lose a word at one end and gain some."""
    found = {quote}
    for page in pages:
        before, hit, after = page.partition(quote)
        if hit:
            words, left, right = quote.split(), before.split()[-3:], after.split()[:3]
            for cut in (0, 1):
                found.add(" ".join(words[cut:] + right))
                found.add(" ".join(left + words[: len(words) - cut]))
    return {
        q
        for q in found
        if any(q in page for page in pages) and _same_passage(q, quote, pages)
    }


@pytest.mark.parametrize("st", SELECTED)
def test_every_wrong_link_loses_credit(st):
    exp, _ = saved(st)
    pages = [" ".join(page.split()) for page in saved_pages(st)]
    count = range(len(exp["opportunities"]))
    options = [list(c) for n in range(len(count) + 1) for c in combinations(count, n)]
    for i, item in enumerate(exp["evidence"]):
        for quote in shifted(" ".join(item["quote"].split()), pages):
            for links in options:
                pred = copy.deepcopy(exp)
                pred["evidence"][i] |= {"quote": quote, "opportunity_indexes": links}
                tally = score_state(exp, pred, pages)[0]
                right = links == item["opportunity_indexes"]
                lost = tally.total["evidence_links"] - tally.earned["evidence_links"]
                assert lost == (0 if right else 1), (item["field"], quote, links)


def test_no_public_page_is_incomplete(tmp_path, capsys):
    d = make_fixtures(tmp_path) / "XX"
    (d / "meta.json").write_text('{"fetch_error":"no_public_page"}')
    (d / "text.txt").unlink()
    assert "refused incomplete: XX" in run(tmp_path, capsys)[1]


def test_no_opportunity():
    exp = {
        **EXPECTED,
        "opportunities": [],
        "requirements": [],
        "evidence": [],
        "state": dict.fromkeys(EXPECTED["state"]),
    }
    t, extra, missing = score_state(exp, exp, "Historical awards only.")
    assert t.earned == t.total and not extra and not missing
    assert score_state(exp, {**EXPECTED, "requirements": []}, TEXT)[1] == 2


def test_selected_fixtures(capsys, tmp_path):
    assert sorted(p.name for p in STATES_DIR.iterdir() if p.is_dir()) == SELECTED
    code, out = run(tmp_path, capsys, fixtures=STATES_DIR)
    assert code == 0 and out.splitlines()[-1] == "eval: 0.0000 (0 states, 0 fields)"
    for st in SELECTED:
        assert f"refused unapproved: {st}" in out


@pytest.mark.parametrize("st", SELECTED)
def test_saved_answers(st):
    d = STATES_DIR / st
    doc = json.loads((d / "expected.json").read_text())
    assert set(doc) == {"approved", "expected"} and doc["approved"] is False
    exp = doc["expected"]
    Draft202012Validator(load_extraction_schema()).validate(exp)
    assert exp["federal_caps"] == []
    pages = []
    for source in [d, *sorted((d / "sources").glob("*/"))]:
        meta = json.loads((source / "meta.json").read_text())
        assert meta["url"].startswith("https://")
        assert "snapshot_path" not in meta
        if source == d:
            assert not meta.get("fetch_error")
            assert meta.get("sources", []) == sorted(
                p.name for p in (d / "sources").glob("*/")
            )
        if meta.get("fetch_error"):
            assert not (source / "text.txt").exists()
            continue
        assert meta["final_url"] and meta["fetched_at"] and meta["redacted"]
        if "original_text_sha256" in meta:
            assert re.fullmatch("[a-f0-9]{64}", meta["original_text_sha256"])
            assert meta["original_text_sha256"] != meta["sha256"]
        raw = (source / "text.txt").read_bytes()
        assert meta["sha256"] == hashlib.sha256(raw).hexdigest()
        if meta["method"] == "pdf":
            replay = pdf_to_text((source / "page.pdf").read_bytes(), meta["url"])
        else:
            name = "rendered.html" if meta["method"] == "browser" else "page.html"
            replay = html_to_text(decode_html((source / name).read_bytes(), None))
        assert replay.encode() == raw
        pages.append(replay)
    quotes = [e["quote"] for e in exp["evidence"]] + [
        r["evidence_quote"] for r in exp["requirements"]
    ]
    for q in quotes:
        assert any(quote_in_text(q, page) for page in pages)
    assert pages
    tally, extra, missing = score_state(exp, exp, pages)
    assert tally.earned == tally.total and not extra and not missing


@pytest.mark.parametrize("st", SELECTED)
def test_fixture_privacy(st):
    for path in (STATES_DIR / st).rglob("*"):
        if not path.is_file():
            continue
        if path.suffix == ".pdf":
            pdf = PdfReader(path)
            assert not pdf.metadata and "/Metadata" not in pdf.root_object
            assert "/AcroForm" not in pdf.root_object
            assert all("/Annots" not in p for p in pdf.pages)
            data = " ".join(p.extract_text() for p in pdf.pages)
        else:
            data = unquote(unescape(path.read_text()))
        for public in (
            "CMP-info@cms.hhs.gov",
            "CMP-Info@cms.hhs.gov",
            "CMS-info@cms.hhs.gov",
            "DPH.HCR.CMPGRANT@illinois.gov",
            "INCMP@health.IN.gov",
            "ltc.licensing@azdhs.gov",
            "slcrcmp@health.mo.gov",
            "(217) 782-5180",
            "(317) 233-1325",
            "(317) 233-7442",
            "602-542-1025",
            "602-542-0883",
            "1-800-457-8283",
            "1-888-311-1846",
            "304.558.0050",
            "304.957.7615",
            "304.558.2278",
            "304.558.1992",
        ):
            data = data.replace(public, "")
        private = re.compile(
            r"@|(?:\(\d{3}\)|\b\d{3})[-. ]?\d{3}[-. ]?\d{4}\b|"
            r"/(?:home|tmp|Users)/|[A-Z]:\\|file://|mailto:|tel:|"
            r"\b(?:Governor|Commissioner|Dr\.)\s+[A-Z][a-z]+\s+[A-Z][a-z]+"
        )
        if private.search(data):
            pytest.fail(f"Review contacts and paths in {path.relative_to(STATES_DIR)}")


MEETING_ACCESS = re.compile(
    r"webex\.com|(?:passcode|access code|meeting (?:number|id)):?\s+(?!Meeting Link:)\S",
    re.IGNORECASE,
)


def pdf_contents(pdf: PdfReader) -> str:
    """Visible text, object dictionaries, and decoded streams with split strings joined."""
    parts = [p.extract_text() for p in pdf.pages]
    for number in range(1, int(pdf.trailer["/Size"])):
        obj = pdf.get_object(number)
        parts.append(repr(obj))
        if hasattr(obj, "get_data") and obj.get("/Subtype") != "/Image":
            data = obj.get_data().decode("latin-1")
            parts.append(data)
            parts.append("".join(re.findall(r"\(((?:\\.|[^\\()])*)\)", data)))
    return "\n".join(parts)


def test_meeting_access_check_reads_split_pdf_strings():
    writer = PdfWriter()
    stream = StreamObject()
    stream.set_data(b"BT [(example.we) -2 (bex.c) 4 (om)] TJ ET")
    writer.add_blank_page(72, 72)[NameObject("/Contents")] = writer._add_object(
        stream.flate_encode()
    )
    body = BytesIO()
    writer.write(body)
    assert MEETING_ACCESS.search(pdf_contents(PdfReader(body)))


def test_no_saved_file_has_meeting_access():
    assert MEETING_ACCESS.search("Meeting passcode: example1")
    for path in STATES_DIR.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix == ".pdf":
            text = pdf_contents(PdfReader(path))
        else:
            text = path.read_text().replace("Webinar passcode and join link", "")
        if MEETING_ACCESS.search(text):
            pytest.fail(f"Meeting access details in {path.relative_to(STATES_DIR)}")


def test_separate_sources(tmp_path, capsys):
    d = make_fixtures(tmp_path) / "XX"
    left, right = TEXT.split("\n", 1)
    save_page(d, left)
    linked = d / "sources" / "rules"
    linked.mkdir(parents=True)
    save_page(linked, right)
    make_preds(tmp_path)
    assert report_of(tmp_path, capsys)[2]["overall"]["score"] == 1
    pred = copy.deepcopy(EXPECTED)
    pred["evidence"][0]["quote"] = left + " Letter of support required."
    make_preds(tmp_path, pred)
    assert report_of(tmp_path, capsys)[2]["states"]["XX"]["unverified_quote"] == [
        "funding_max"
    ]
    (linked / "meta.json").write_text('{"fetch_error":"connect"}')
    assert "refused incomplete: XX" in run(tmp_path, capsys)[1]


def test_normalization_and_exact_contacts():
    pred = copy.deepcopy(EXPECTED)
    opp = pred["opportunities"][0]
    opp["eligible_applicants"].reverse()
    opp["administering_agency"] = " EXAMPLE department  of health!"
    opp["application_contact"] = "CMP-GRANTS@example.org."
    pred["state"]["contact_phone"] = "  555-0100 "
    pred["state"]["contact_email"] = "CMP-office@example.org"
    tally = score_state(EXPECTED, pred, TEXT)[0]
    assert tally.wrong == ["state::contact_email"]


def test_date_occurrences_cannot_share_a_quote():
    exp = copy.deepcopy(EXPECTED)
    window = "Apply May 1 through May 8 or June 1 through June 8."
    exp["evidence"].extend(
        [
            quoted("intake_type", window, 0),
            quoted("open_date", "May 1", 0),
            quoted("open_date", "June 1", 0),
        ]
    )
    pred = copy.deepcopy(exp)
    pred["evidence"].pop()
    pred["evidence"][-1]["quote"] = window
    t = score_state(exp, pred, TEXT + " " + window)[0]
    assert t.total["open_date"] == 2 and t.earned["open_date"] == 1
    assert t.unverified == ["open_date"]


def saved(st):
    d = STATES_DIR / st
    exp = json.loads((d / "expected.json").read_text())["expected"]
    return exp, " ".join((d / "text.txt").read_text().split())


def citations(exp, field):
    return [e["quote"] for e in exp["evidence"] if e["field"] == field]


def test_arizona_grant_section_needs_a_browser():
    exp, text = saved("AZ")
    d = STATES_DIR / "AZ"
    assert json.loads((d / "meta.json").read_text())["method"] == "browser"
    plain, rendered = (
        " ".join(html_to_text((d / name).read_text()).split())
        for name in ("page.html", "rendered.html")
    )
    assert rendered == text
    assert "Civil Money Penalty Reinvestment Program" in plain  # the menu entry
    # Menu and footer, on both pages.
    shared = {"title", "administering_agency", "contact_phone", "mailing_address"}
    section = [e["quote"] for e in exp["evidence"] if e["field"] not in shared]
    section += [r["evidence_quote"] for r in exp["requirements"]]
    for quote in section:
        assert quote_in_text(quote, rendered) and not quote_in_text(quote, plain)


def test_arizona_takes_applications_by_email_all_year():
    exp, text = saved("AZ")
    (opp,) = exp["opportunities"]
    assert opp["intake_type"] == "rolling" and opp["application_method"] == "email"
    assert not citations(exp, "open_date") and not citations(exp, "close_date")
    assert "submitted electronically using the LMS" in text  # facility licences only
    assert not any("LMS" in r["evidence_quote"] for r in exp["requirements"])


def test_kentucky_year_round():
    exp, text = saved("KY")
    assert "Applications may be submitted year-round" in text
    assert exp["opportunities"][0]["intake_type"] == "rolling"
    assert not citations(exp, "open_date") and not citations(exp, "close_date")


def test_illinois_notice():
    exp, text = saved("IL")
    (opp,) = exp["opportunities"]
    assert opp["title"] in text and "Fiscal Year 2026" in opp["title"]
    assert (
        "Grief and Loss Training" in text
        and "Alzheimer’s and other Dementia Training" in text
    )
    assert "deadlines provided in the individual NOFOs" in text
    assert opp["funding_min"] is opp["funding_max"] is None
    assert not citations(exp, "open_date") and not citations(exp, "close_date")
    assert "yearly cycle" in (STATES_DIR / "IL/sources/program/text.txt").read_text()
    assert opp["intake_type"] == "annual_cycle"


def test_indiana_windows():
    exp, text = saved("IN")
    assert exp["opportunities"][0]["intake_type"] == "recurring_windows"
    windows = [
        "March 1 to April 30",
        "July 1 to August 31",
        "November 1 to December 31",
    ]
    for window in windows:
        assert window in text and any(
            window in q for q in citations(exp, "intake_type")
        )
    for i, field in enumerate(["open_date", "close_date"]):
        assert citations(exp, field) == [w.split(" to ")[i] for w in windows]


def test_ohio_process():
    exp, text = saved("OH")
    assert (STATES_DIR / "OH/page.pdf").read_bytes().startswith(b"%PDF")
    assert "at least one time per year" in text and "rev. 1/13/26" in text
    assert exp["opportunities"][0]["intake_type"] == "annual_cycle"
    assert not citations(exp, "open_date") and not citations(exp, "close_date")
    for phrase in [
        "sixty (60) days",
        "budget spreadsheet",
        "letters of support from nursing facilities, as appropriate",
    ]:
        assert any(phrase in r["evidence_quote"] for r in exp["requirements"])


def test_west_virginia_options():
    exp, text = saved("WV")
    d = STATES_DIR / "WV"
    assert (
        json.loads((d / "meta.json").read_text())["url"]
        in (d / "sources/index/page.html").read_text()
    )
    assert (
        "CMP Application Form 2025" in text
        and "CMP Application Budget Spreadsheet" in text
    )
    assert "quarterly period" in text and "via mail or email" in text
    assert [(o["funding_min"], o["funding_max"]) for o in exp["opportunities"]] == [
        (1000, 5000),
        (1000, 25000),
        (1000, 50000),
    ]
    assert all(o["intake_type"] is None for o in exp["opportunities"])


def test_virginia_announcements():
    exp, text = saved("VA")
    assert "projects that have received funding" in text
    assert "$552,900 award total, 3-year project" in text
    assert not exp["opportunities"] and not exp["requirements"]
    assert not any(
        e["field"].startswith("funding_") or e["field"].endswith("_date")
        for e in exp["evidence"]
    )


def test_tennessee_applications():
    exp, text = saved("TN")
    notice, equipment = exp["opportunities"]
    assert "Application Deadline September 25, 2026" in text
    assert citations(exp, "close_date") == ["Application Deadline September 25, 2026"]
    assert (
        notice["application_method"] == "online"
        and notice["application_contact"] in text
    )
    assert (
        "A maximum use of $3,000 per facility"
        in (STATES_DIR / "TN/sources/program/text.txt").read_text()
    )
    assert (
        equipment["funding_min"],
        equipment["funding_max"],
        equipment["funding_basis"],
    ) == (0, 3000, "facility")
    assert equipment["application_contact"] is None
    for st in ("TN", "WV"):
        assert (
            "CMS-Approved Application Form"
            in (STATES_DIR / st / "sources/form/text.txt").read_text()
        )


def test_missouri_deadline():
    exp, text = saved("MO")
    assert "July 1, 2026 – June 30, 2027" in text
    assert citations(exp, "close_date") == [
        "Applications must be received by April 1, 2026"
    ]
    assert not citations(exp, "open_date")
    (opp,) = exp["opportunities"]
    assert opp["intake_type"] is opp["funding_min"] is opp["funding_max"] is None


def test_missing_linked_directory_blocks_baseline(tmp_path, capsys):
    for st in SELECTED:
        fx = make_fixtures(tmp_path, state=st)
        make_preds(tmp_path, state=st)
    path = fx / "TN/meta.json"
    path.write_text(
        json.dumps({**json.loads(path.read_text()), "sources": ["overview"]})
    )
    code, out = run(tmp_path, capsys, "--write-baseline")
    assert (
        code and "refused incomplete: TN" in out and not (fx / "baseline.json").exists()
    )


def test_real_refusals_and_unresolved_sources(tmp_path, capsys):
    code, out = run(tmp_path, capsys, fixtures=STATES_DIR)
    assert not code
    failures = {}
    for path in STATES_DIR.glob("*/sources/*/meta.json"):
        meta = json.loads(path.read_text())
        if meta.get("fetch_error"):
            failures[str(path.parent.relative_to(STATES_DIR))] = meta["fetch_error"]
    assert not failures
    assert "incomplete" not in out
    assert not (STATES_DIR / "baseline.json").exists()
    assert not (STATES_DIR / "OH/sources").exists()


# Each cap: topic heading, requirement sentence, and the closing words of its quote.
TN_CAPS = {
    "Training to Improve Quality of Care": (
        (
            "Training projects are capped at $6,000 per nursing home per year, "
            "up to $18,000 for three years."
        ),
        (
            "Maximum Project Funding Per Nursing Home Per Year -$6,000, "
            "(max of $18,000 for a three-year project)"
        ),
    ),
    "Activities to Improve Quality of Life": (
        (
            "Quality of life activities are capped at $6,000 per nursing home per year "
            "for each topic, up to $18,000 for three years."
        ),
        (
            "Maximum Project Funding Per Nursing Home Per Year for each topic -$6,000, "
            "(max of $18,000 for a three-year project)"
        ),
    ),
    "Resident or Family Councils": (
        (
            "Resident or family council projects are capped at $6,000 per nursing home, "
            "one time."
        ),
        "Maximum project funding per nursing home-$6,000 (one-time funding)",
    ),
    "Consumer Information": (
        "Consumer information projects are capped at $6,000 per nursing home, one time.",
        "Maximum project funding per nursing home-$6,000 (one-time funding)",
    ),
}


def check_tennessee_caps(exp, rfa):
    caps = {
        r["requirement"]: r["evidence_quote"]
        for r in exp["requirements"]
        if r["kind"] == "budget_rule" and "$6,000" in r["evidence_quote"]
    }
    assert set(caps) == {sentence for sentence, _ in TN_CAPS.values()}
    for topic, (sentence, cap) in TN_CAPS.items():
        quote = caps[sentence]
        assert quote.startswith(f"{topic} •") and quote.endswith(cap)
        assert quote in rfa
        assert not any(f"{other} •" in quote for other in TN_CAPS if other != topic)


def test_tennessee_rfa_caps():
    exp, _ = saved("TN")
    rfa = " ".join((STATES_DIR / "TN/sources/overview/text.txt").read_text().split())
    # Caps differ by topic (yearly, three-year, one-time), so no single maximum is right.
    assert exp["opportunities"][0]["funding_max"] is None
    check_tennessee_caps(exp, rfa)

    def cap(doc, word):
        return next(r for r in doc["requirements"] if r["requirement"].startswith(word))

    swapped = copy.deepcopy(exp)
    a, b = cap(swapped, "Training projects"), cap(swapped, "Quality of life")
    a["evidence_quote"], b["evidence_quote"] = b["evidence_quote"], a["evidence_quote"]
    amount = copy.deepcopy(exp)
    rule = cap(amount, "Consumer information")
    rule["requirement"] = rule["requirement"].replace("$6,000", "$5,000")
    for broken in (swapped, amount):
        with pytest.raises(AssertionError):
            check_tennessee_caps(broken, rfa)


def test_tennessee_deadlines():
    exp, _ = saved("TN")
    assert citations(exp, "close_date") == ["Application Deadline September 25, 2026"]
    rules = {r["requirement"]: r["evidence_quote"] for r in exp["requirements"]}
    for sentence, ending in {
        "Submit the application by 2:00 p.m. Central Time on September 25, 2026.": (
            "Deadline for Applications 2:00 p.m. September 25, 2026"
        ),
        "Submit written questions by 1:00 p.m. Central Time on September 2, 2026.": (
            "Written “Questions & Comments” Deadline 1:00 p.m. September 2, 2026"
        ),
    }.items():
        assert rules[sentence].startswith("EVENT Time (Central Time)")
        assert rules[sentence].endswith(ending)


@pytest.mark.parametrize(
    ("kind", "word", "phrase"),
    [
        ("submission_rule", "significant", "significant inconsistencies"),
        ("submission_rule", "online submission time", "No other clock or watch"),
        (
            "submission_rule",
            "legal counsel",
            "It is imperative that each applicant review the entire Sample Contract with their legal counsel",
        ),
        ("submission_rule", "may lead to rejection", "non-responsive and rejected"),
        ("submission_rule", "not considered", "Any later requests"),
        ("other", "cannot be appealed", "no appeal process"),
    ],
)
def test_tennessee_rfa_terms(kind, word, phrase):
    exp, _ = saved("TN")
    (rule,) = [r for r in exp["requirements"] if phrase in r["evidence_quote"]]
    assert rule["kind"] == kind and word in rule["requirement"]


@pytest.mark.parametrize("st", ["KY", "IN", "TN"])
def test_association_and_vendor_applicants(st):
    exp, _ = saved(st)
    applicants = exp["opportunities"][0]["eligible_applicants"]
    quote = " ".join(citations(exp, "eligible_applicants"))
    assert "industry_association" in applicants and "associations" in quote
    assert ("commercial_vendor" in applicants) == ("contractors" in quote)


def test_kentucky_handbook_omits_contact_table():
    handbook = (STATES_DIR / "KY/sources/handbook/text.txt").read_text()
    assert "Letters of Support Mandatory Documentation Requirement" in handbook
    assert "State Agency Email Phone Address" not in handbook


def test_cap_needs_amount_not_a_digit():
    pred = copy.deepcopy(EXPECTED)
    pred["evidence"][3]["quote"] = "0"
    assert score_state(EXPECTED, pred, TEXT)[0].unverified == ["funding_min"]


def test_duplicate_amount_context():
    exp, _ = saved("WV")
    pages = [p.read_text() for p in (STATES_DIR / "WV").rglob("text.txt")]
    pred = copy.deepcopy(exp)
    minima = [e for e in pred["evidence"] if e["field"] == "funding_min"]
    minima[1]["quote"] = minima[0]["quote"]
    assert score_state(exp, pred, pages)[0].earned["funding_min"] == 2


def test_incomplete_pending_answer(tmp_path, capsys):
    fx = make_fixtures(tmp_path, approved=False)
    (fx / "XX/expected.json").write_text('{"approved":false,"expected":{}}')
    _, out = run(tmp_path, capsys)
    assert "refused unapproved: XX" in out and "refused incomplete: XX" in out


def test_missing_first_option_preserves_later_evidence():
    exp, _ = saved("WV")
    pages = [p.read_text() for p in (STATES_DIR / "WV").rglob("text.txt")]
    pred = copy.deepcopy(exp)
    pred["opportunities"].pop(0)
    for key in ("requirements", "evidence"):
        pred[key] = [r for r in pred[key] if r["opportunity_indexes"] != [0]]
        for item in pred[key]:
            kept = [i - 1 for i in item["opportunity_indexes"] if i]
            item["opportunity_indexes"] = kept
    tally, extra, missing = score_state(exp, pred, pages)
    assert (extra, missing) == (0, 1)
    assert tally.earned["funding_min"] == tally.earned["funding_max"] == 2
    assert not tally.unverified


@pytest.mark.parametrize("field", ["contact_page_url", "mailing_address"])
def test_contact_requires_its_own_evidence(field):
    value = (
        "https://example.org/office"
        if field == "contact_page_url"
        else "100 Example Street"
    )
    exp = copy.deepcopy(EXPECTED)
    exp["state"][field] = value
    exp["evidence"].append(quoted(field, value))
    text = TEXT + " " + value
    pred = copy.deepcopy(exp)
    pred["state"][field] = " " + value + " "
    assert score_state(exp, pred, text)[0].earned[field] == 1
    pred["evidence"].pop()
    assert score_state(exp, pred, text)[0].unverified == [field]


@pytest.mark.parametrize("st", ["TN", "WV"])
def test_standalone_requirement_quotes_score_in_full(st):
    exp, _ = saved(st)
    pred = copy.deepcopy(exp)
    directory = STATES_DIR / st
    form = (directory / "sources/form/text.txt").read_text()
    quotes = [
        (
            "Additionally, the applicant must submit project results to demonstrate "
            "successful implementation before duplicating the project in other nursing homes."
        ),
        "Please identify the category applicable to this project.",
    ]
    for quote in quotes:
        assert quote in form
    if st == "WV":
        quotes.append(
            next(
                line
                for line in (directory / "text.txt").read_text().splitlines()
                if line.endswith("direct care staff")
            )
        )
    for quote in quotes:
        (rule,) = [r for r in pred["requirements"] if quote in r["evidence_quote"]]
        rule["evidence_quote"] = quote
    pages = [p.read_text() for p in directory.rglob("text.txt")]
    tally, extra, missing = score_state(exp, pred, pages)
    assert tally.earned == tally.total and not extra and not missing


@pytest.mark.parametrize("st", ["TN", "WV"])
def test_application_form_rules(st):
    exp, _ = saved(st)
    form = (STATES_DIR / st / "sources/form/text.txt").read_text()
    for kind, phrase in [
        ("budget_rule", "MUST be the same as the amount reflected"),
        ("budget_rule", "detailed line-item budget"),
        ("budget_rule", "certified bed count"),
        ("budget_rule", "include justification in the budget spreadsheet"),
        ("eligibility", "must target a different set of nursing homes"),
        ("reporting", "reported using the CMS-approved criteria"),
        ("submission_rule", "no later than six (6) months"),
        ("submission_rule", "Objectives must be achievable"),
        ("submission_rule", "implementation timeline"),
        ("submission_rule", "physical items"),
    ]:
        (rule,) = [r for r in exp["requirements"] if phrase in r["evidence_quote"]]
        assert rule["kind"] == kind and rule["evidence_quote"] in form


@pytest.mark.parametrize(
    ("st", "heading", "end", "count"),
    [
        ("KY", "Permitted uses of CMP funds include:", "Prohibited uses", 4),
        ("IN", "the following types of projects:", "Click here", 5),
    ],
)
def test_permitted_uses(st, heading, end, count):
    exp, _ = saved(st)
    text = (STATES_DIR / st / "text.txt").read_text()
    section = text.split(heading)[1].split(end)[0]
    uses = [line for line in section.splitlines() if line.endswith(".")]
    assert len(uses) == count
    for use in uses:
        (rule,) = [r for r in exp["requirements"] if r["evidence_quote"] == use]
        assert rule["kind"] == "allowable_use"


@pytest.mark.parametrize(
    ("quote", "credit"),
    [
        ("must be received by April 1, 2026, to be considered for funding", 1),
        ("April 1, 2026, to be considered for funding", 0),
        ("July 1, 2026 – June 30, 2027", 0),
        ("Policy effective April 1, 2026", 0),
        ("must be received by April 1, 2026, to be approved", 0),
    ],
)
def test_deadline_overlap(quote, credit):
    exp, text = saved("MO")
    pred = copy.deepcopy(exp)
    next(e for e in pred["evidence"] if e["field"] == "close_date")["quote"] = quote
    tally = score_state(exp, pred, text + " Policy effective April 1, 2026.")[0]
    assert tally.earned["close_date"] == credit
    assert tally.unverified == ([] if credit else ["close_date"])


def test_window_overlap_requires_same_occurrence():
    exp = copy.deepcopy(EXPECTED)
    exp["evidence"].extend(
        [
            quoted("intake_type", "Applications open May 1 through May 9", 0),
            quoted("open_date", "May 1", 0),
            quoted("close_date", "May 9", 0),
        ]
    )
    text = (
        TEXT
        + " Applications open May 1 through May 9 at noon. Offices open May 1 daily."
    )
    pred = copy.deepcopy(exp)
    pred["evidence"][-1]["quote"] = "through May 9 at noon"
    pred["evidence"][-2]["quote"] = "open May 1 daily"
    tally = score_state(exp, pred, text)[0]
    assert tally.earned["close_date"] == 1
    assert tally.unverified == ["open_date"]


@pytest.mark.parametrize(
    ("st", "kind", "phrase"),
    [
        ("OH", "submission_rule", "Partial applications will be rejected"),
        ("OH", "allowable_use", "protect, support, or improve"),
        ("IL", "submission_rule", "learning objectives which outline deliverables"),
        ("IL", "other", "IDPH Health Equity Checklist"),
        ("WV", "allowable_use", "responsible parties"),
        ("TN", "budget_rule", "including shipping costs"),
    ],
)
def test_additional_state_rules(st, kind, phrase):
    exp, _ = saved(st)
    assert any(
        r["kind"] == kind and phrase in r["evidence_quote"] for r in exp["requirements"]
    )


CONTACTS = {"contact_email", "contact_phone", "mailing_address", "contact_page_url"}


@pytest.mark.parametrize("st", SELECTED)
def test_saved_answers_link_to_their_grants(st):
    exp, _ = saved(st)
    count = len(exp["opportunities"])
    for item in exp["requirements"] + exp["evidence"]:
        indexes = item["opportunity_indexes"]
        assert indexes == sorted(set(indexes)) and all(i < count for i in indexes)
    for e in exp["evidence"]:
        assert (e["opportunity_indexes"] == []) == (e["field"] in CONTACTS)
    # A rule on every grant is written as an empty list.
    if count > 1:
        assert all(len(r["opportunity_indexes"]) < count for r in exp["requirements"])


@pytest.mark.parametrize(
    ("st", "phrase", "indexes"),
    [
        ("TN", "including shipping costs", [1]),
        ("TN", "list the type of equipment", [1]),
        ("TN", "CMS-Approved Application Form", [0]),
        ("TN", "only one proposal per Request", [0]),
        ("TN", "existing statutory programs", []),
        ("TN", "For refreshments", []),
        ("WV", "$1,000 - $50,000", [2]),
        ("WV", "(at no cost)", [2]),
        ("WV", "CMS-Approved Application Form", []),
        ("WV", "via mail or email", []),
        ("WV", "priority consideration", []),
        ("WV", "Only nursing facilities that participate in Medicaid", [0, 1]),
        ("WV", "No matching funds", [0, 1]),
        ("WV", "shall not use the grant funds for payroll", [0, 1]),
        ("WV", "on its cost report", [0, 1]),
        ("WV", "history of recurring deficient practice", [0, 1]),
        ("WV", "may use the grant funds for training", [0, 1]),
        ("WV", "Receiving grant funds in one (1) quarterly", [0, 1]),
        ("KY", "Complete the CMP Fund Application", [0]),
        ("KY", "Payment for capital improvements", []),
    ],
)
def test_saved_rule_names_its_grant(st, phrase, indexes):
    exp, _ = saved(st)
    (rule,) = [r for r in exp["requirements"] if phrase in r["evidence_quote"]]
    assert rule["opportunity_indexes"] == indexes
