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

SCORER_VERSION = "6"
SELECTED = frozenset({"KY", "IL", "IN", "OH", "WV", "VA", "TN", "MO"})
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
    return collapse(s).casefold().rstrip(".,;:!? ")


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


def _score_values(t: _Tally, rows: list[tuple], quotes: dict, references: dict) -> None:
    # Keep repeated values tied to their individual reference passages.
    pending = defaultdict(list)
    for label, expected, predicted in rows:
        for field, value in expected.items():
            correct = predicted is not None and same(field, value, predicted[field])
            if value is None or field not in QUOTED:
                t.add(field, correct, label if predicted is not None else None)
                continue
            if (
                field == "funding_min"
                and value == 0
                and expected["funding_max"] is not None
            ):
                value = expected["funding_max"]
            refs = references[field]
            ref = next((r for r in refs if _supports(field, value, r)), None)
            if ref:
                refs.remove(ref)
            if correct:
                pending[field].append((label, value, ref))
            else:
                t.add(field, False, label if predicted is not None else None)

    for field, slots in pending.items():
        candidates = [
            [
                i
                for i, (_, value, ref) in enumerate(slots)
                if ref and (ref in q or q in ref) and _supports(field, value, q)
            ]
            for q in quotes[field]
        ]
        verified = _match_slots(candidates)
        for i, (label, _, _) in enumerate(slots):
            t.add(field, i in verified, label)
            if i not in verified:
                t.unverified.append(field)


def _match_slots(candidates: list[list[int]]) -> set[int]:
    assigned = {}

    def assign(index: int, seen: set[int]) -> bool:
        for slot in candidates[index]:
            if slot in seen:
                continue
            seen.add(slot)
            if slot not in assigned or assign(assigned[slot], seen):
                assigned[slot] = index
                return True
        return False

    for index in sorted(range(len(candidates)), key=lambda i: len(candidates[i])):
        assign(index, set())
    return set(assigned)


def _score_dates(t: _Tally, references: dict, pred: dict, pages: list[str]) -> None:
    for field in ("open_date", "close_date"):
        wanted = references[field]
        quotes = [collapse(e["quote"]) for e in pred["evidence"] if e["field"] == field]
        # Match the narrowest passages first. A whole window still earns only one slot.
        candidates = [
            [
                i
                for i, anchor in enumerate(wanted)
                if q
                and any(
                    q in page
                    and _supports_date(q, anchor, references["intake_type"], page)
                    for page in pages
                )
            ]
            for q in quotes
        ]
        assigned = _match_slots(candidates)
        for slot in range(max(len(wanted), len(quotes))):
            t.add(field, slot in assigned, "date")
            if slot not in assigned:
                t.unverified.append(field)


def _supports_date(quote: str, anchor: str, windows: list[str], page: str) -> bool:
    dates = DATE.findall(anchor)
    if not dates:
        return bool(anchor) and anchor in quote
    if not set(dates).issubset(DATE.findall(quote)):
        return False
    contexts = [w for w in windows if anchor in w]
    if not contexts and dates == [anchor]:
        return quote == anchor
    if anchor not in dates:
        contexts.append(anchor)
    return any(_date_overlap(page, quote, context, dates) for context in contexts)


def _date_overlap(page: str, quote: str, context: str, dates: list[str]) -> bool:
    if context in quote or (quote in context and context in page):
        return True
    # A repeated date elsewhere on the page cannot establish window context.
    for reference in re.finditer(re.escape(context), page):
        for prediction in re.finditer(re.escape(quote), page):
            start = max(reference.start(), prediction.start())
            end = min(reference.end(), prediction.end())
            shared = page[start:end]
            if set(dates).issubset(DATE.findall(shared)) and re.search(
                r"\b[A-Za-z]+\b", DATE.sub("", shared)
            ):
                return True
    return False


def score_state(
    expected: dict, pred: dict, text: str | list[str]
) -> tuple[_Tally, int, int]:
    t = _Tally()
    pages = [collapse(page) for page in ([text] if isinstance(text, str) else text)]
    references = defaultdict(list)
    for e in expected["evidence"]:
        references[e["field"]].append(collapse(e["quote"]))
    quotes = defaultdict(list)
    for e in pred["evidence"]:
        q = collapse(e["quote"])
        if q and any(q in page for page in pages):
            quotes[e["field"]].append(q)
    pred_opps = defaultdict(deque)
    for opportunity in pred["opportunities"]:
        pred_opps[norm(opportunity["title"])].append(opportunity)
    missing = 0
    rows = []
    for eo in expected["opportunities"]:
        matches = pred_opps[norm(eo["title"])]
        if not matches:
            missing += 1
            rows.append((eo["title"], eo, None))
            t.wrong.append(f"{eo['title']}::missing")
            continue
        po = matches.popleft()
        rows.append((eo["title"], eo, po))
    extra = sum(map(len, pred_opps.values()))
    for _ in range(extra):
        for f in OPP_FIELDS:
            t.zero(f)
        t.wrong.append("opportunity::extra")
    rows.append(("state", expected["state"], pred["state"]))
    _score_values(t, rows, quotes, references)
    pred_req = defaultdict(deque)
    for req in pred["requirements"]:
        pred_req[norm(req["requirement"])].append(req)
    for req in expected["requirements"]:
        matches = pred_req[norm(req["requirement"])]
        match = matches.popleft() if matches else None
        if match is None:
            missing += 1
            t.add("requirements", False, "requirement-missing")
        else:
            q = collapse(match["evidence_quote"])
            supported = any(q in page for page in pages) and quote_in_text(
                req["evidence_quote"], q
            )
            t.add("requirements", supported, "requirement")
            if not supported:
                t.unverified.append("requirements")
        t.add("kind", match is not None and req["kind"] == match["kind"], "requirement")
    for _ in range(sum(map(len, pred_req.values()))):
        extra += 1
        t.add("requirements", False, "requirement-extra")
        t.zero("kind")
    _score_dates(t, references, pred, pages)
    t.add("federal_caps", pred["federal_caps"] == expected["federal_caps"], "state")
    return t, extra, missing


def _ratio(earned: float, total: float, empty: float = 1.0) -> float:
    return round(earned / total, 4) if total else empty


def _reject_constant(value: str) -> None:
    raise ValueError(value)


def _load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)


def load_fixtures(fixtures: Path) -> list[Path]:
    return (
        sorted(p for p in fixtures.iterdir() if p.is_dir()) if fixtures.is_dir() else []
    )


def _pages(d: Path) -> list[str]:
    pages = []
    linked = sorted((d / "sources").glob("*/"))
    for source in [d, *linked]:
        meta = _load_json(source / "meta.json")
        if not isinstance(meta, dict) or meta.get("fetch_error"):
            return []
        if (
            source == d
            and "sources" in meta
            and meta["sources"] != [p.name for p in linked]
        ):
            return []
        method = meta.get("method")
        if method not in ("http", "pdf", "browser") or not all(
            meta.get(k) for k in ("url", "final_url", "fetched_at")
        ):
            return []
        raw = source / ("page.pdf" if method == "pdf" else "page.html")
        if not raw.stat().st_size or (
            method == "browser" and not (source / "rendered.html").stat().st_size
        ):
            return []
        data = (source / "text.txt").read_bytes()
        if not data.strip() or hashlib.sha256(data).hexdigest() != meta.get("sha256"):
            return []
        pages.append(data.decode("utf-8"))
    return pages


def _complete(expected: dict, pages: list[str]) -> bool:
    if not pages or expected["federal_caps"]:
        return False
    if any(
        not any(quote_in_text(e["quote"], page) for page in pages)
        for e in expected["evidence"]
    ):
        return False
    tally, _, _ = score_state(expected, expected, pages)
    return tally.total == tally.earned


def evaluate(predictions: Path, fixtures: Path) -> tuple[dict, dict[str, list[str]]]:
    """Return the report and refusal reasons by state."""
    validator = Draft202012Validator(load_extraction_schema())
    refused: dict[str, list[str]] = {}
    states: dict[str, dict] = {}
    f_earned: dict[str, float] = {}
    f_total: dict[str, float] = {}
    f_unver: dict[str, int] = {}
    for d in load_fixtures(fixtures):
        reasons = []
        try:
            doc = _load_json(d / "expected.json")
            if isinstance(doc, dict) and doc.get("approved") is False:
                reasons.append("unapproved")
            pages = _pages(d)
            if (
                not isinstance(doc, dict)
                or set(doc) != {"approved", "expected"}
                or not isinstance(doc["approved"], bool)
                or not validator.is_valid(doc["expected"])
                or not _complete(doc["expected"], pages)
            ):
                reasons.append("incomplete")
        except (OSError, ValueError):
            reasons.append("incomplete")
        if reasons:
            refused[d.name] = reasons
            continue
        pfile = predictions / f"{d.name}.json"
        entry: dict = {"extra": 0, "missing": 0, "unverified_quote": [], "wrong": []}
        if not pfile.is_file():
            entry["missing_prediction"] = True
            entry["missing"] = len(doc["expected"]["opportunities"]) + len(
                doc["expected"]["requirements"]
            )
            t = _zero_tally(doc["expected"])
        else:
            try:
                pred = _load_json(pfile)
            except (ValueError, OSError):
                pred = None
            if validator.is_valid(pred):
                t, entry["extra"], entry["missing"] = score_state(
                    doc["expected"], pred, pages
                )
            else:
                entry["invalid_prediction"] = True
                entry["missing"] = len(doc["expected"]["opportunities"]) + len(
                    doc["expected"]["requirements"]
                )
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
    for e in expected["evidence"]:
        if e["field"] in ("open_date", "close_date"):
            t.zero(e["field"])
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
    for st, reasons in refused.items():
        for reason in reasons:
            print(f"refused {reason}: {st}")
    o = report["overall"]
    print(f"eval: {o['score']:.4f} ({o['states']} states, {o['fields']} fields)")
    if write_baseline:
        if refused or set(report["states"]) != SELECTED:
            print(
                "baseline not written: empty, incomplete or unapproved fixtures",
                file=sys.stderr,
            )
            return 1
        baseline.write_text(_dump(baseline_doc(report, fixtures)), encoding="utf-8")
    if report_path:
        report_path.write_text(_dump(report), encoding="utf-8")
    return 0
