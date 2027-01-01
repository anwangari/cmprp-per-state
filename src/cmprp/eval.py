"""Score extraction output against approved expected answers (SPEC §6 Eval)."""

import hashlib
import json
import re
import sys
import tempfile
from collections import Counter, defaultdict, deque
from decimal import Decimal
from pathlib import Path

from jsonschema import Draft202012Validator

from .schema import load_extraction_schema

SCORER_VERSION = "7"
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
NO_GRANT = -1  # a predicted link to a grant that matched nothing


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
    for label, grant, expected, predicted in rows:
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
            ref = next(
                (r for r in refs if r[0] == grant and _supports(field, value, r[2])),
                None,
            )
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
                if ref
                and ref[:2] == (grant, links)
                and (ref[2] in q or q in ref[2])
                and _supports(field, value, q)
            ]
            for grant, links, q in quotes[field]
        ]
        verified = _match_slots(candidates)
        for i, (label, _, _) in enumerate(slots):
            t.add(field, i in verified, label)
            if i not in verified:
                t.unverified.append(field)


def _match_slots(candidates: list[list]) -> set:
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


def _score_dates(
    t: _Tally, expected: dict, pred: dict, grants: dict, pages: list[str]
) -> None:
    def linked(answer: dict, field: str, positions: dict) -> list[tuple]:
        return [
            (_links(e, positions), collapse(e["quote"]))
            for e in answer["evidence"]
            if e["field"] == field
        ]

    own = {i: i for i in range(len(expected["opportunities"]))}
    intake = linked(expected, "intake_type", own)

    def windows(links: frozenset[int]) -> list[str]:
        return [w for near, w in intake if near == links or near & links]

    for field in ("open_date", "close_date"):
        wanted = linked(expected, field, own)
        quotes = linked(pred, field, grants)
        # Match the narrowest passages first. A whole window still earns only one slot.
        candidates = [
            [
                i
                for i, (wanted_links, anchor) in enumerate(wanted)
                if q
                and links == wanted_links
                and any(
                    q in page and _supports_date(q, anchor, windows(links), page)
                    for page in pages
                )
            ]
            for links, q in quotes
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


def _links(item: dict, grants: dict[int, int]) -> frozenset[int]:
    """Expected positions of the grants that a rule or quote names."""
    indexes = item["opportunity_indexes"]
    if len(set(indexes)) < len(indexes):  # the build rejects a repeat
        return frozenset({NO_GRANT})
    return frozenset(grants.get(index, NO_GRANT) for index in indexes)


def _per_grant(links: frozenset[int], quote: str) -> list[tuple]:
    """One entry per grant, so a shared quote supports the field for each."""
    return [(grant, links, quote) for grant in sorted(links) or [None]]


def _pair_requirements(
    expected: list[dict], predicted: list[dict], grants: dict[int, int]
) -> tuple[list[dict | None], int]:
    """Prediction for each expected rule by wording, and the number left over.

    A rule can repeat across grants, so the same grants are paired first.
    """
    pools = defaultdict(list)
    for req in predicted:
        pools[norm(req["requirement"])].append(req)
    pairs: list[dict | None] = [None] * len(expected)
    for same_grants in (True, False):
        for i, req in enumerate(expected):
            pool = pools[norm(req["requirement"])]
            for k, candidate in enumerate(pool):
                linked = _links(candidate, grants) == set(req["opportunity_indexes"])
                if pairs[i] is None and (linked or not same_grants):
                    pairs[i] = pool.pop(k)
                    break
    return pairs, sum(map(len, pools.values()))


def _same_passage(a: str, b: str, pages: list[str]) -> bool:
    """True if two quotes share at least half of the shorter one, in one place."""

    def starts(quote: str, page: str) -> list[int]:
        # The lookahead also finds occurrences that overlap each other.
        return [m.start() for m in re.finditer(f"(?={re.escape(quote)})", page)]

    return any(
        2 * (min(i + len(a), j + len(b)) - max(i, j)) >= min(len(a), len(b))
        for page in pages
        for i in starts(a, page)
        for j in starts(b, page)
    )


def _score_links(
    t: _Tally, expected: dict, pred: dict, grants: dict, pages: list[str]
) -> None:
    """Check the grants of every predicted quote from a reference's passage.

    Other quotes are not judged: another passage may support the field as well.
    """
    references = defaultdict(list)
    for e in expected["evidence"]:
        links = frozenset(e["opportunity_indexes"])
        references[e["field"]].append((links, collapse(e["quote"])))
    candidates = defaultdict(list)
    for e in pred["evidence"]:
        q, refs = collapse(e["quote"]), references[e["field"]]
        near = [i for i, (_, ref) in enumerate(refs) if _same_passage(q, ref, pages)]
        if q and near:
            # A reference counts once per quote, or once in all if it is repeated.
            texts = Counter(ref for _, ref in refs)
            slots = [
                (i, None if texts[refs[i][1]] > 1 else q)
                for i in near
                if refs[i][0] == _links(e, grants)
            ]
            candidates[e["field"]].append(slots)
    for field, judged in candidates.items():
        right = len(_match_slots(judged))
        for n in range(len(judged)):
            t.add("evidence_links", n < right, field)


def score_state(
    expected: dict, pred: dict, text: str | list[str]
) -> tuple[_Tally, int, int]:
    t = _Tally()
    pages = [collapse(page) for page in ([text] if isinstance(text, str) else text)]
    references = defaultdict(list)
    for e in expected["evidence"]:
        links = frozenset(e["opportunity_indexes"])
        references[e["field"]] += _per_grant(links, collapse(e["quote"]))
    pred_opps = defaultdict(deque)
    for j, opportunity in enumerate(pred["opportunities"]):
        pred_opps[norm(opportunity["title"])].append((j, opportunity))
    missing = 0
    rows = []
    grants: dict[int, int] = {}
    # Order decides between equal titles; the build rejects two in one state.
    for i, eo in enumerate(expected["opportunities"]):
        matches = pred_opps[norm(eo["title"])]
        if not matches:
            missing += 1
            rows.append((eo["title"], i, eo, None))
            t.wrong.append(f"{eo['title']}::missing")
            continue
        j, po = matches.popleft()
        grants[j] = i
        rows.append((eo["title"], i, eo, po))
    quotes = defaultdict(list)
    for e in pred["evidence"]:
        q = collapse(e["quote"])
        if q and any(q in page for page in pages):
            quotes[e["field"]] += _per_grant(_links(e, grants), q)
    extra = sum(map(len, pred_opps.values()))
    for _ in range(extra):
        for f in OPP_FIELDS:
            t.zero(f)
        t.wrong.append("opportunity::extra")
    rows.append(("state", None, expected["state"], pred["state"]))
    _score_values(t, rows, quotes, references)
    pairs, unpaired = _pair_requirements(
        expected["requirements"], pred["requirements"], grants
    )
    for req, match in zip(expected["requirements"], pairs, strict=True):
        if match is None:
            missing += 1
            t.add("requirements", False, "requirement-missing")
        else:
            q = collapse(match["evidence_quote"])
            supported = any(q in page for page in pages) and quote_in_text(
                req["evidence_quote"], q
            )
            linked = _links(match, grants) == set(req["opportunity_indexes"])
            label = "requirement-grant" if supported else "requirement"
            t.add("requirements", supported and linked, label)
            if not supported:
                t.unverified.append("requirements")
        t.add("kind", match is not None and req["kind"] == match["kind"], "requirement")
    for _ in range(unpaired):
        extra += 1
        t.add("requirements", False, "requirement-extra")
        t.zero("kind")
    _score_dates(t, expected, pred, grants, pages)
    _score_links(t, expected, pred, grants, pages)
    t.add("federal_caps", pred["federal_caps"] == expected["federal_caps"], "state")
    return t, extra, missing


def _ratio(earned: float, total: float, empty: float = 1.0) -> float:
    return round(earned / total, 4) if total else empty


def _reject_constant(value: str) -> None:
    raise ValueError(value)


def load_json(path: Path):
    """Parsed JSON. NaN and Infinity raise ValueError."""
    return json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)


def load_fixtures(fixtures: Path) -> list[Path]:
    return (
        sorted(p for p in fixtures.iterdir() if p.is_dir()) if fixtures.is_dir() else []
    )


def _pages(d: Path) -> list[str]:
    pages = []
    linked = sorted((d / "sources").glob("*/"))
    for source in [d, *linked]:
        meta = load_json(source / "meta.json")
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


def _links_valid(expected: dict) -> bool:
    """Indexes name listed grants once each, and no contact quote has any."""
    own = {i: i for i in range(len(expected["opportunities"]))}
    return all(
        NO_GRANT not in _links(item, own)
        and not (item["opportunity_indexes"] and item.get("field") in STATE_FIELDS)
        for item in expected["requirements"] + expected["evidence"]
    )


def _complete(expected: dict, pages: list[str]) -> bool:
    if not pages or expected["federal_caps"] or not _links_valid(expected):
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
            doc = load_json(d / "expected.json")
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
                pred = load_json(pfile)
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
        t.zero("evidence_links")
        if e["field"] in ("open_date", "close_date"):
            t.zero(e["field"])
    return t


def _least_report(fixtures: Path) -> dict:
    """The report on answers without content: every report holds at least this."""
    empty = ("opportunities", "requirements", "evidence", "federal_caps")
    answer = {key: [] for key in empty} | {"state": dict.fromkeys(STATE_FIELDS)}
    with tempfile.TemporaryDirectory() as tmp:
        for d in load_fixtures(fixtures):
            Path(tmp, f"{d.name}.json").write_text(json.dumps(answer))
        return evaluate(Path(tmp), fixtures)[0]


def is_score(value) -> bool:
    return type(value) in (int, float) and 0 <= value <= 1


def _has_shape(expected, found) -> bool:
    if isinstance(expected, dict):
        return isinstance(found, dict) and all(
            key in found
            and (
                is_score(found[key]) if key == "score" else _has_shape(part, found[key])
            )
            for key, part in expected.items()
        )
    if type(expected) is int:
        return type(found) is int and found >= 0
    return type(found) is type(expected)


def is_complete(report: dict, fixtures: Path) -> bool:
    """Is this a whole report of this scorer on these fixtures? The slots and scores
    of its fields, and of its states, must give the overall ones."""
    least = _least_report(fixtures)
    if not _has_shape(least, report) or report["scorer_version"] != SCORER_VERSION:
        return False
    if report["states"].keys() != least["states"].keys():
        return False
    counts = {state: entry["fields"] for state, entry in least["states"].items()}
    if any(report["states"][state]["fields"] < n for state, n in counts.items()):
        return False
    field = least["fields"]["federal_caps"]  # some fields are not in every report
    if not all(_has_shape(field, entry) for entry in report["fields"].values()):
        return False
    overall = report["overall"]
    for part, count in (("fields", "slots"), ("states", "fields")):
        entries = report[part].values()
        total = sum(entry[count] for entry in entries)
        mean = sum(entry["score"] * entry[count] for entry in entries) / max(total, 1)
        # Each score is rounded to four digits.
        if total != overall["fields"] or abs(mean - overall["score"]) > 0.00011:
            return False
    return overall["states"] == len(report["states"])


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
