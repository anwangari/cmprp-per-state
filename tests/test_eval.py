import copy
import hashlib
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pypdf import PdfReader

from cmprp.cli import main
from cmprp.eval import quote_in_text
from cmprp.fetch.text import decode_html, html_to_text, pdf_to_text
from cmprp.schema import load_extraction_schema

STATES_DIR = Path(__file__).parent / "fixtures" / "states"

TEXT = (
    "Awards of up to $50,000 per project.\n"
    "Send applications to cmp-grants@example.org by email.\n"
    "Contact the office at cmp-office@example.org or 555-0100."
)

OPP_A = {
    "title": "Synthetic Quality Grant",
    "administering_agency": "Example Department of Health",
    "eligible_applicants": ["nursing_facility", "nonprofit"],
    "intake_type": "rolling",
    "funding_min": None,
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
            "evidence_quote": "Send applications to cmp-grants@example.org",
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
        {"field": "funding_max", "quote": "Awards of up to $50,000"},
        {
            "field": "application_contact",
            "quote": "Send applications to cmp-grants@example.org",
        },
        {"field": "contact_email", "quote": "cmp-office@example.org"},
        {"field": "contact_phone", "quote": "555-0100"},
    ],
    "federal_caps": [],
}


def make_fixtures(root: Path, approved: bool = True, state: str = "XX") -> Path:
    d = root / "fx" / state
    d.mkdir(parents=True)
    (d / "text.txt").write_text(TEXT)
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
    assert f["funding_min"]["score"] == 1.0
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
    (state_dir / "text.txt").write_text(TEXT + "\n" + quote)
    path = state_dir / "expected.json"
    doc = json.loads(path.read_text())
    doc["expected"]["evidence"].append({"field": "close_date", "quote": quote})
    path.write_text(json.dumps(doc))
    pred = doc["expected"]
    make_preds(tmp_path, pred)
    _, _, rep = report_of(tmp_path, capsys)
    assert rep["fields"]["close_date"]["score"] == 1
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
    make_fixtures(tmp_path)
    make_preds(tmp_path)
    code, _ = run(tmp_path, capsys, "--write-baseline")
    assert code == 0
    base = json.loads((tmp_path / "fx" / "baseline.json").read_text())
    assert base["overall"] == 1.0
    assert base["states"] == {"XX": 1.0}
    assert base["scorer_version"]
    assert [f["state"] for f in base["fixtures"]] == ["XX"]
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


# --- committed fixtures -------------------------------------------------

STATE_DIRS = sorted(p for p in STATES_DIR.glob("*/") if (p / "expected.json").exists())


def _collapse(s: str) -> str:
    return " ".join(s.split())


def test_state_fixture_set_is_the_proposed_eight():
    assert [p.name for p in STATE_DIRS] == sorted(
        ["PA", "GA", "MI", "OH", "WI", "MT", "LA", "ND"]
    )


@pytest.mark.parametrize("d", STATE_DIRS, ids=lambda p: p.name)
def test_fixture_text_hash(d):
    meta = json.loads((d / "meta.json").read_text())
    assert meta["sha256"] == hashlib.sha256((d / "text.txt").read_bytes()).hexdigest()


@pytest.mark.parametrize("d", STATE_DIRS, ids=lambda p: p.name)
def test_raw_snapshot_replays_fixture_text(d):
    meta = json.loads((d / "meta.json").read_text())
    text = (d / "text.txt").read_text(encoding="utf-8")
    if d.name in {"MI", "LA"}:
        assert meta["fetch_error"] and "snapshot_path" not in meta
        assert not list(d.glob("page.*")) and text == ""
        expected = json.loads((d / "expected.json").read_text())["expected"]
        assert all(value is None for value in expected.pop("state").values())
        assert all(value == [] for value in expected.values())
        return

    assert meta["snapshot_path"] and "fetch_error" not in meta
    name = "page.pdf" if d.name == "OH" else "page.html"
    assert list(d.glob("page.*")) == [d / name]
    body = (d / name).read_bytes()
    if name == "page.pdf":
        replay = pdf_to_text(body, meta["url"])
        pdf = PdfReader(d / name)
        assert not pdf.metadata and pdf.xmp_metadata is None
    else:
        replay = html_to_text(decode_html(body, None))
    assert text and replay == text


@pytest.mark.parametrize("d", STATE_DIRS, ids=lambda p: p.name)
def test_expected_validates_against_schema(d):
    doc = json.loads((d / "expected.json").read_text())
    assert set(doc) == {"approved", "expected"}
    assert isinstance(doc["approved"], bool)
    errs = list(
        Draft202012Validator(load_extraction_schema()).iter_errors(doc["expected"])
    )
    assert errs == []


@pytest.mark.parametrize("d", STATE_DIRS, ids=lambda p: p.name)
def test_every_expected_quote_is_in_snapshot_text(d):
    exp = json.loads((d / "expected.json").read_text())["expected"]
    text = (d / "text.txt").read_text(encoding="utf-8")
    quotes = [e["quote"] for e in exp["evidence"]]
    quotes += [r["evidence_quote"] for r in exp["requirements"]]
    for q in quotes:
        assert quote_in_text(q, text), q
        assert _collapse(q) in _collapse(text)


STATED = (
    "funding_min",
    "funding_max",
    "application_contact",
)
STATE_STATED = ("contact_email", "contact_phone", "mailing_address", "contact_page_url")


@pytest.mark.parametrize("d", STATE_DIRS, ids=lambda p: p.name)
def test_every_stated_amount_and_contact_has_evidence(d):
    exp = json.loads((d / "expected.json").read_text())["expected"]
    have = {e["field"] for e in exp["evidence"]}
    for o in exp["opportunities"]:
        for f in STATED:
            if o[f] is not None:
                assert f in have, (o["title"], f)
    for f in STATE_STATED:
        if exp["state"][f] is not None:
            assert f in have, f


@pytest.mark.parametrize("d", STATE_DIRS, ids=lambda p: p.name)
def test_expected_starts_unapproved_and_has_no_personal_contacts(d):
    doc = json.loads((d / "expected.json").read_text())
    assert doc["approved"] is False  # only the operator flips this
    blob = json.dumps(doc["expected"]).lower()
    for local in ("@gmail.", "@yahoo.", "@hotmail."):
        assert local not in blob
