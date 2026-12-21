"""Score extraction output against approved expected answers (SPEC §6 Eval)."""

import hashlib
import json
import sys
from collections import defaultdict, deque
from pathlib import Path

from jsonschema import Draft202012Validator

from .schema import load_extraction_schema

SCORER_VERSION = "1"
DEFAULT_FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "states"

OPP_FIELDS = (
    "title",
    "administering_agency",
    "eligible_applicants",
    "intake_type",
    "funding_min",
    "funding_max",
    "funding_basis",
    "application_method",
    "application_contact",
)
STATE_FIELDS = (
    "agency",
    "contact_email",
    "contact_phone",
    "mailing_address",
    "contact_page_url",
)
TEXT_FIELDS = {
    "title",
    "administering_agency",
    "application_contact",
    "agency",
    "mailing_address",
}
TRIM_FIELDS = {"contact_email", "contact_phone", "contact_page_url"}
# Fields that need a verified quote before they earn credit.
QUOTED = {
    "funding_min",
    "funding_max",
    "application_contact",
    "contact_email",
    "contact_phone",
    "mailing_address",
    "contact_page_url",
}


def collapse(s: str) -> str:
    return " ".join(s.split())


def quote_in_text(quote: str, text: str) -> bool:
    """True if the quote is a verbatim substring of text, whitespace collapsed."""
    q = collapse(quote)
    return bool(q) and q in collapse(text)


def norm(s: str) -> str:
    return collapse(s).lower().rstrip(".,;:!?")


def same(field: str, expected, predicted) -> bool:
    if expected is None or predicted is None:
        return expected is None and predicted is None
    if field == "eligible_applicants":
        return set(expected) == set(predicted)
    if field in TEXT_FIELDS:
        return norm(str(expected)) == norm(str(predicted))
    if field in TRIM_FIELDS:
        return str(expected).strip() == str(predicted).strip()
    return expected == predicted


class _Tally:
    """Earned/total slots per field name, for one state."""

    def __init__(self) -> None:
        self.earned: dict[str, float] = {}
        self.total: dict[str, float] = {}
        self.wrong: list[str] = []
        self.unverified: list[str] = []

    def add(self, field: str, ok: bool, label: str | None = None) -> None:
        self.total[field] = self.total.get(field, 0) + 1
        self.earned[field] = self.earned.get(field, 0) + (1 if ok else 0)
        if not ok and label:
            self.wrong.append(f"{label}::{field}")

    def zero(self, field: str) -> None:
        self.add(field, False)


def _verified(pred: dict, field: str, text: str) -> bool:
    return any(
        e["field"] == field and quote_in_text(e["quote"], text)
        for e in pred["evidence"]
    )


def _score_value(
    t: _Tally, field: str, exp, got, pred: dict, text: str, label: str
) -> None:
    if not same(field, exp, got):
        t.add(field, False, label)
    elif exp is not None and field in QUOTED and not _verified(pred, field, text):
        t.add(field, False, label)
        t.unverified.append(field)
    else:
        t.add(field, True)


def score_state(expected: dict, pred: dict, text: str) -> tuple[_Tally, int, int]:
    t = _Tally()
    pred_opps = defaultdict(deque)
    for opportunity in pred["opportunities"]:
        pred_opps[norm(opportunity["title"])].append(opportunity)
    missing = 0
    for eo in expected["opportunities"]:
        matches = pred_opps[norm(eo["title"])]
        if not matches:
            missing += 1
            for f in OPP_FIELDS:
                t.zero(f)
            t.wrong.append(f"{eo['title']}::missing")
            continue
        po = matches.popleft()
        for f in OPP_FIELDS:
            _score_value(t, f, eo[f], po[f], pred, text, eo["title"])
    extra = sum(map(len, pred_opps.values()))
    for _ in range(extra):
        for f in OPP_FIELDS:
            t.zero(f)
        t.wrong.append("opportunity::extra")
    for f in STATE_FIELDS:
        _score_value(t, f, expected["state"][f], pred["state"][f], pred, text, "state")
    pred_req = defaultdict(deque)
    for req in pred["requirements"]:
        pred_req[norm(req["requirement"])].append(req)
    for req in expected["requirements"]:
        matches = pred_req[norm(req["requirement"])]
        match = matches.popleft() if matches else None
        t.add("requirements", match is not None, "requirement-missing")
        t.add("kind", match is not None and req["kind"] == match["kind"], "requirement")
    for _ in range(sum(map(len, pred_req.values()))):
        t.add("requirements", False, "requirement-extra")
        t.zero("kind")
    # B04 represents stated dates only in evidence.
    for field in ("open_date", "close_date"):
        wanted = {
            collapse(e["quote"]) for e in expected["evidence"] if e["field"] == field
        }
        got = {collapse(e["quote"]) for e in pred["evidence"] if e["field"] == field}
        if wanted or got:
            verified = all(quote_in_text(q, text) for q in got) and bool(got)
            t.add(field, wanted == got and verified, "date")
            if not verified:
                t.unverified.append(field)
    return t, extra, missing


def _ratio(earned: float, total: float, empty: float = 1.0) -> float:
    return round(earned / total, 4) if total else empty


def _load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_fixtures(fixtures: Path) -> list[Path]:
    return sorted(p for p in fixtures.iterdir() if (p / "expected.json").exists())


def evaluate(predictions: Path, fixtures: Path) -> tuple[dict, list[str]]:
    """Return (report, refused state codes)."""
    validator = Draft202012Validator(load_extraction_schema())
    refused: list[str] = []
    states: dict[str, dict] = {}
    f_earned: dict[str, float] = {}
    f_total: dict[str, float] = {}
    f_unver: dict[str, int] = {}
    for d in load_fixtures(fixtures):
        doc = _load_json(d / "expected.json")
        if not doc["approved"]:
            refused.append(d.name)
            continue
        text = (d / "text.txt").read_text(encoding="utf-8")
        pfile = predictions / f"{d.name}.json"
        entry: dict = {"extra": 0, "missing": 0, "unverified_quote": [], "wrong": []}
        if not pfile.is_file():
            entry["missing_prediction"] = True
            entry["missing"] = len(doc["expected"]["opportunities"])
            t = _zero_tally(doc["expected"])
        else:
            try:
                pred = _load_json(pfile)
            except (UnicodeDecodeError, json.JSONDecodeError):
                pred = None
            if validator.is_valid(pred):
                t, entry["extra"], entry["missing"] = score_state(
                    doc["expected"], pred, text
                )
            else:
                entry["invalid_prediction"] = True
                entry["missing"] = len(doc["expected"]["opportunities"])
                t = _zero_tally(doc["expected"])
        entry["unverified_quote"] = sorted(t.unverified)
        entry["wrong"] = sorted(t.wrong)
        entry["fields"] = sum(t.total.values())
        entry["score"] = _ratio(sum(t.earned.values()), sum(t.total.values()))
        states[d.name] = entry
        for f in t.total:
            f_earned[f] = f_earned.get(f, 0) + t.earned[f]
            f_total[f] = f_total.get(f, 0) + t.total[f]
            f_unver[f] = f_unver.get(f, 0) + t.unverified.count(f)
    report = {
        "fields": {
            f: {
                "score": _ratio(f_earned[f], f_total[f]),
                "slots": int(f_total[f]),
                "unverified_quote": f_unver[f],
            }
            for f in sorted(f_total)
        },
        "overall": {
            "score": _ratio(sum(f_earned.values()), sum(f_total.values()), 0.0),
            "states": len(states),
            "fields": int(sum(f_total.values())),
            "extra": sum(s["extra"] for s in states.values()),
            "missing": sum(s["missing"] for s in states.values()),
            "unverified_quote": sum(
                len(s["unverified_quote"]) for s in states.values()
            ),
        },
        "scorer_version": SCORER_VERSION,
        "states": states,
    }
    return report, refused


def _zero_tally(expected: dict) -> _Tally:
    """Every slot of the expected answer scores 0."""
    t = _Tally()
    for _ in expected["opportunities"]:
        for f in OPP_FIELDS:
            t.zero(f)
    for f in STATE_FIELDS:
        t.zero(f)
    for _ in expected["requirements"]:
        t.zero("requirements")
        t.zero("kind")
    for field in ("open_date", "close_date"):
        if any(e["field"] == field for e in expected["evidence"]):
            t.zero(field)
    return t


def baseline_doc(report: dict, fixtures: Path) -> dict:
    return {
        "fixtures": [
            {
                "state": d.name,
                "expected_sha256": hashlib.sha256(
                    (d / "expected.json").read_bytes()
                ).hexdigest(),
            }
            for d in load_fixtures(fixtures)
        ],
        "overall": report["overall"]["score"],
        "scorer_version": SCORER_VERSION,
        "states": {s: v["score"] for s, v in sorted(report["states"].items())},
    }


def _dump(obj: dict) -> str:
    return json.dumps(obj, indent=2, sort_keys=True) + "\n"


def run_eval(
    predictions: Path,
    fixtures: Path = DEFAULT_FIXTURES,
    report_path: Path | None = None,
    write_baseline: bool = False,
) -> int:
    report, refused = evaluate(predictions, fixtures)
    for st in refused:
        print(f"refused unapproved: {st}")
    o = report["overall"]
    print(f"eval: {o['score']:.4f} ({o['states']} states, {o['fields']} fields)")
    if write_baseline:
        if refused:
            print("baseline not written: unapproved fixtures", file=sys.stderr)
            return 1
        (fixtures / "baseline.json").write_text(
            _dump(baseline_doc(report, fixtures)), encoding="utf-8"
        )
    if report_path:
        report_path.write_text(_dump(report), encoding="utf-8")
    return 0
