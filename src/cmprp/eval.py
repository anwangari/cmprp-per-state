"""Score extraction output against approved expected answers (SPEC §6 Eval)."""

import hashlib
import json
import re
import sys
from collections import defaultdict, deque
from decimal import Decimal
from pathlib import Path

from jsonschema import Draft202012Validator

from .schema import load_extraction_schema

SCORER_VERSION = "3"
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


AMOUNT = re.compile(r"(?<![\d,.])\d+(?:,\d{3})*(?:\.\d+)?(?!\d|[,.]\d)")
DATE = re.compile(
    r"\b(?:(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r"\.? \d{1,2}(?:st|nd|rd|th)?(?:,? \d{4})?|\d{4}-\d\d-\d\d|\d{1,2}/\d{1,2}/\d{2,4})\b",
    re.IGNORECASE,
)


def _supports(field: str, value, quote: str) -> bool:
    if field in {"funding_min", "funding_max"}:
        return any(
            Decimal(n.replace(",", "")) == Decimal(str(value))
            for n in AMOUNT.findall(quote)
        )
    return bool(collapse(value)) and collapse(value).casefold() in quote.casefold()


def _score_value(
    t: _Tally,
    field: str,
    exp,
    got,
    quotes: dict[str, list[str]],
    label: str,
    cap=None,
) -> None:
    if not same(field, exp, got):
        t.add(field, False, label)
        return
    if exp is not None and field in QUOTED:
        # A cap is also evidence for the dictionary's implicit zero minimum.
        value = cap if field == "funding_min" and got == 0 and cap is not None else got
        for q in quotes[field]:
            if _supports(field, value, q):
                quotes[field].remove(q)
                break
        else:
            t.add(field, False, label)
            t.unverified.append(field)
            return
    t.add(field, True)


def _score_dates(t: _Tally, expected: dict, pred: dict, text: str) -> None:
    # Bare endpoints can recur in policy dates and calendar-quarter headings.
    windows = [
        collapse(e["quote"])
        for e in expected["evidence"]
        if e["field"] == "intake_type"
    ]
    for field in ("open_date", "close_date"):
        wanted = [
            collapse(e["quote"]) for e in expected["evidence"] if e["field"] == field
        ]
        quotes = [collapse(e["quote"]) for e in pred["evidence"] if e["field"] == field]
        if not wanted and not quotes:
            continue
        covered = set()
        verified = bool(quotes)
        for q in quotes:
            matches = {
                anchor for anchor in wanted if _supports_date(q, anchor, windows)
            }
            if not matches or q not in text:
                verified = False
            covered.update(matches)
        t.add(field, verified and covered == set(wanted), "date")
        if not verified:
            t.unverified.append(field)


def _supports_date(quote: str, anchor: str, windows: list[str]) -> bool:
    dates = DATE.findall(anchor)
    if not dates:
        return bool(anchor) and anchor in quote
    if not set(dates).issubset(DATE.findall(quote)):
        return False
    contexts = [w for w in windows if anchor in DATE.findall(w)] or [anchor]
    return any(quote in context or context in quote for context in contexts)


def _supports_requirement(quote: str, evidence: str, references: set[str]) -> bool:
    if evidence and evidence in quote:
        return True
    # A shared list introduction or earlier bullet cannot identify a later rule.
    return (
        len(quote.split()) >= 4
        and quote in evidence
        and not any(
            quote in other and other in evidence for other in references - {evidence}
        )
    )


def score_state(expected: dict, pred: dict, text: str) -> tuple[_Tally, int, int]:
    t = _Tally()
    text = collapse(text)
    quotes = defaultdict(list)
    for e in pred["evidence"]:
        q = collapse(e["quote"])
        if q and q in text:
            quotes[e["field"]].append(q)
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
            _score_value(t, f, eo[f], po[f], quotes, eo["title"], eo["funding_max"])
    extra = sum(map(len, pred_opps.values()))
    for _ in range(extra):
        for f in OPP_FIELDS:
            t.zero(f)
        t.wrong.append("opportunity::extra")
    for f in STATE_FIELDS:
        _score_value(t, f, expected["state"][f], pred["state"][f], quotes, "state")
    references = {collapse(r["evidence_quote"]) for r in expected["requirements"]}
    pred_req = defaultdict(deque)
    for req in pred["requirements"]:
        pred_req[norm(req["requirement"])].append(req)
    for req in expected["requirements"]:
        matches = pred_req[norm(req["requirement"])]
        match = matches.popleft() if matches else None
        if match is None:
            t.add("requirements", False, "requirement-missing")
        else:
            q = collapse(match["evidence_quote"])
            supported = q in text and _supports_requirement(
                q, collapse(req["evidence_quote"]), references
            )
            t.add("requirements", supported, "requirement")
            if not supported:
                t.unverified.append("requirements")
        t.add("kind", match is not None and req["kind"] == match["kind"], "requirement")
    for _ in range(sum(map(len, pred_req.values()))):
        t.add("requirements", False, "requirement-extra")
        t.zero("kind")
    _score_dates(t, expected, pred, text)
    t.add("federal_caps", pred["federal_caps"] == expected["federal_caps"], "state")
    return t, extra, missing


def _ratio(earned: float, total: float, empty: float = 1.0) -> float:
    return round(earned / total, 4) if total else empty


def _load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_fixtures(fixtures: Path) -> list[Path]:
    return sorted(p for p in fixtures.iterdir() if p.is_dir())


def evaluate(predictions: Path, fixtures: Path) -> tuple[dict, list[str]]:
    """Return (report, refused state codes)."""
    validator = Draft202012Validator(load_extraction_schema())
    refused: list[str] = []
    states: dict[str, dict] = {}
    f_earned: dict[str, float] = {}
    f_total: dict[str, float] = {}
    f_unver: dict[str, int] = {}
    for d in load_fixtures(fixtures):
        if not all((d / name).is_file() for name in ("expected.json", "text.txt")):
            refused.append(d.name)
            continue
        doc = _load_json(d / "expected.json")
        if doc.get("approved") is not True:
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
    t.zero("federal_caps")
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
    baseline = fixtures / "baseline.json"
    if report_path:
        for reserved in (baseline, DEFAULT_FIXTURES / "baseline.json"):
            if report_path.resolve() == reserved.resolve() or (
                reserved.exists()
                and report_path.exists()
                and report_path.samefile(reserved)
            ):
                print("report path reserved for --write-baseline", file=sys.stderr)
                return 1
    report, refused = evaluate(predictions, fixtures)
    for st in refused:
        missing = [
            name
            for name in ("expected.json", "text.txt")
            if not (fixtures / st / name).is_file()
        ]
        if missing:
            print(f"refused incomplete: {st} missing {', '.join(missing)}")
        else:
            print(f"refused unapproved: {st}")
    o = report["overall"]
    print(f"eval: {o['score']:.4f} ({o['states']} states, {o['fields']} fields)")
    if write_baseline:
        if refused or not report["states"]:
            print(
                "baseline not written: empty, incomplete or unapproved fixtures",
                file=sys.stderr,
            )
            return 1
        baseline.write_text(_dump(baseline_doc(report, fixtures)), encoding="utf-8")
    if report_path:
        report_path.write_text(_dump(report), encoding="utf-8")
    return 0
