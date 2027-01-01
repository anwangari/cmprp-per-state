"""Drift test: docs/DATA_DICTIONARY.md vs generated DDL vs extraction.schema.json."""

import re
from pathlib import Path

import duckdb
import pytest

from cmprp.schema import create_tables, load_extraction_schema
from cmprp.schema.ddl import generate_ddl

ROOT = Path(__file__).resolve().parent.parent
DD_PATH = ROOT / "docs" / "DATA_DICTIONARY.md"
FIX_DOC = Path(__file__).parent / "fixtures" / "schema" / "valid_page.json"
TABLES = ["opportunities", "requirements", "states", "federal_caps", "evidence"]
SQL_TYPES = {
    "text": "VARCHAR",
    "list of text": "VARCHAR[]",
    "date": "DATE",
    "number (USD)": "DECIMAL(14,2)",
    "integer": "INTEGER",
    "boolean": "BOOLEAN",
}
# DD columns whose allowed values are listed in the meaning text or Vocabularies.
VOCAB_COLUMNS = {
    "opportunities": [
        "eligible_applicants",
        "intake_type",
        "open_date_basis",
        "close_date_basis",
        "status",
        "funding_basis",
        "funding_source",
        "application_method",
        "review_status",
    ],
    "requirements": ["scope", "kind"],
    "states": ["fetch_status"],
}
# DD says "Same, for `close_date`." instead of repeating the values.
SAME_AS = {("opportunities", "close_date_basis"): "open_date_basis"}
# extraction-schema location of each LLM vocabulary
SCHEMA_VOCAB = {
    ("opportunities", "eligible_applicants"),
    ("opportunities", "intake_type"),
    ("opportunities", "funding_basis"),
    ("opportunities", "application_method"),
    ("requirements", "kind"),
}
STATE_ABB_TABLES = ["opportunities", "requirements", "states"]
TOP_KEY = {
    "opportunities": "opportunities",
    "requirements": "requirements",
    "states": "state",
    "federal_caps": "federal_caps",
    "evidence": "evidence",
}


# ---- parsers (take text so tests can feed drifted copies) -------------------


def parse_dd(text: str) -> dict[str, list[dict]]:
    """table -> [{name, type, filled_by, meaning}] in DD order."""
    out: dict[str, list[dict]] = {}
    for m in re.finditer(
        r"^## \d+\. `(\w+)`\s*\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL
    ):
        rows = []
        for line in m.group(2).splitlines():
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) == 4 and cells[0].startswith("`"):
                rows.append(
                    {
                        "name": cells[0].strip("`"),
                        "type": cells[1],
                        "filled_by": cells[2],
                        "meaning": cells[3],
                    }
                )
        out[m.group(1)] = rows
    return out


def parse_vocab_list(text: str) -> dict[str, set[str]]:
    section = re.search(
        r"^## Vocabularies.*?\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL
    )
    vocab = {}
    for line in section.group(1).splitlines():
        m = re.match(r"- `(\w+)`: (.*)", line)
        if m:
            vocab[m.group(1)] = set(re.findall(r"`([\w-]+)`", m.group(2)))
    return vocab


def dd_vocab(text: str) -> dict[tuple[str, str], set[str]]:
    """(table, column) -> allowed values, from the list and the inline meaning text."""
    dd, listed = parse_dd(text), parse_vocab_list(text)
    out = {}
    for table, cols in VOCAB_COLUMNS.items():
        meanings = {r["name"]: r["meaning"] for r in dd[table]}
        for col in cols:
            if (table, col) in SAME_AS:
                out[(table, col)] = out[(table, SAME_AS[(table, col)])]
                continue
            inline = set(re.findall(r"`([\w-]+)`", meanings[col]))
            if col in listed:
                assert not inline or inline == listed[col], (
                    f"{col}: DD disagrees with itself"
                )
                out[(table, col)] = listed[col]
            else:
                out[(table, col)] = inline
    return out


def ddl_columns(sql_conn) -> dict[str, list[tuple[str, str]]]:
    rows = sql_conn.execute(
        "SELECT table_name, column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = 'main' ORDER BY table_name, ordinal_position"
    ).fetchall()
    out: dict[str, list[tuple[str, str]]] = {}
    for t, c, d in rows:
        out.setdefault(t, []).append((c, d))
    return out


def ddl_checks(conn) -> dict[str, list[str]]:
    rows = conn.execute(
        "SELECT table_name, expression FROM duckdb_constraints() "
        "WHERE constraint_type = 'CHECK'"
    ).fetchall()
    out: dict[str, list[str]] = {}
    for t, e in rows:
        out.setdefault(t, []).append(e)
    return out


def ddl_vocab(conn, table: str, column: str) -> set[str] | None:
    """Values enforced by CHECKs that mention the column; None if no CHECK does."""
    hits = [
        e
        for e in ddl_checks(conn).get(table, [])
        if re.search(rf"\b{column}\b", e) and "'" in e
    ]
    if not hits:
        return None
    values: set[str] = set()
    for e in hits:
        for lit in re.findall(r"IN \((.*?)\)|list_value\((.*?)\)", e):
            values |= set(re.findall(r"'([^']*)'", "".join(lit)))
    return values


# ---- schema navigation -------------------------------------------------------


def schema_props(schema: dict, table: str) -> dict:
    top = schema["properties"][TOP_KEY[table]]
    node = top if top["type"] == "object" else top["items"]
    return node["properties"]


def enum_values(prop: dict) -> set[str]:
    node = prop.get("items", prop)
    return {v for v in node["enum"] if v is not None}


# ---- fixtures ----------------------------------------------------------------


@pytest.fixture(scope="module")
def dd_text() -> str:
    return DD_PATH.read_text()


@pytest.fixture(scope="module")
def conn():
    c = duckdb.connect(":memory:")
    create_tables(c)
    return c


@pytest.fixture(scope="module")
def schema() -> dict:
    return load_extraction_schema()


# ---- DDL columns ---------------------------------------------------------------


def test_dd_parses_all_five_tables(dd_text):
    dd = parse_dd(dd_text)
    assert list(dd) == TABLES
    assert all(dd[t] for t in TABLES)


def expected_ddl(dd_rows):
    return [(r["name"], SQL_TYPES[r["type"]]) for r in dd_rows]


def test_ddl_columns_match_dd_names_order_types(dd_text, conn):
    dd, ddl = parse_dd(dd_text), ddl_columns(conn)
    for table in TABLES:
        assert ddl[table] == expected_ddl(dd[table]), table


def test_drift_is_detected_in_ddl(dd_text, conn):
    dd = parse_dd(dd_text)
    rows = dd["opportunities"]
    swapped = [rows[1], rows[0], *rows[2:]]
    assert expected_ddl(swapped) != ddl_columns(conn)["opportunities"]
    assert expected_ddl(rows[:-1]) != ddl_columns(conn)["opportunities"]
    retyped = [dict(rows[0], type="integer"), *rows[1:]]
    assert expected_ddl(retyped) != ddl_columns(conn)["opportunities"]


def test_generate_ddl_tracks_column_edits(dd_text):
    lines = dd_text.splitlines()
    i = next(i for i, line in enumerate(lines) if line.startswith("| `title` |"))
    changed = lines.pop(i).replace("`title` | text", "`new_column` | integer")
    lines.insert(i + 1, changed)
    edited = "\n".join(lines)
    assert edited != dd_text.rstrip()
    with duckdb.connect(":memory:") as db:
        db.execute(generate_ddl(edited))
        assert ddl_columns(db)["opportunities"] == expected_ddl(
            parse_dd(edited)["opportunities"]
        )


@pytest.mark.parametrize(
    "column, marker, value",
    [
        ("eligible_applicants", "- `eligible_applicants`:", "commercial-vendor"),
        ("application_method", "`email`,", "in-person"),
    ],
)
def test_hyphenated_vocabulary_changes_check(dd_text, conn, column, marker, value):
    edited = dd_text.replace(marker, f"{marker} `{value}`,", 1)
    key = ("opportunities", column)
    original = ddl_vocab(conn, *key)
    assert value not in original
    expected = original | {value}
    assert dd_vocab(edited)[key] == expected
    insert = f"INSERT INTO opportunities (opportunity_id, {column}) VALUES (?, ?)"
    with duckdb.connect(":memory:") as db:
        db.execute(generate_ddl(edited))
        assert ddl_vocab(db, *key) == expected
        is_list = column == "eligible_applicants"
        db.execute(insert, ["valid", [value] if is_list else value])
        with pytest.raises(duckdb.ConstraintException):
            db.execute(insert, ["invalid", ["bogus"] if is_list else "bogus"])


def test_conflicting_inline_and_listed_values_fail(dd_text):
    column = "intake_type"
    value = min(parse_vocab_list(dd_text)[column])
    edited = dd_text.replace(f"`{value}`", "`changed_value`", 1)
    with pytest.raises(ValueError, match=column):
        generate_ddl(edited)


def test_unknown_dictionary_type_fails(dd_text):
    with pytest.raises(ValueError, match="unsupported_type"):
        generate_ddl(dd_text.replace("| text |", "| unsupported_type |", 1))


def test_only_primary_keys_are_non_nullable(conn):
    for table in TABLES:
        for _, _, _, required, _, primary in conn.execute(
            f"PRAGMA table_info('{table}')"
        ).fetchall():
            assert required == primary


# ---- extraction schema keys -----------------------------------------------------


def llm_columns(dd_rows) -> list[str]:
    return [r["name"] for r in dd_rows if r["filled_by"].startswith("LLM")]


def test_schema_keys_equal_dd_llm_columns(dd_text, schema):
    dd = parse_dd(dd_text)
    for table in TABLES:
        expected = set(llm_columns(dd[table]))
        if table in ("requirements", "evidence"):
            # Not a column: the build turns it into opportunity_id (#41).
            expected.add("opportunity_indexes")
        assert set(schema_props(schema, table)) == expected, table


def test_all_llm_keys_required_and_objects_closed(schema):
    assert set(schema["required"]) == set(TOP_KEY.values())
    assert schema["additionalProperties"] is False
    for table in TABLES:
        top = schema["properties"][TOP_KEY[table]]
        node = top if top["type"] == "object" else top["items"]
        assert node["additionalProperties"] is False
        assert set(node["required"]) == set(node["properties"]), table


def test_drift_is_detected_in_schema(dd_text, schema):
    dd = parse_dd(dd_text)
    cols = llm_columns(dd["opportunities"])
    assert set(schema_props(schema, "opportunities")) != set(cols + ["opportunity_id"])
    assert set(schema_props(schema, "opportunities")) != set(cols[:-1])


NON_NULLABLE = {
    ("opportunities", "title"),
    ("requirements", "kind"),
    ("requirements", "requirement"),
    ("requirements", "evidence_quote"),
    ("evidence", "field"),
    ("evidence", "quote"),
    ("federal_caps", "category"),
}
SCHEMA_TYPES = {
    "text": ("string", {}),
    "number (USD)": ("number", {"minimum": 0}),
    "integer": ("integer", {"minimum": 0}),
}


def type_names(prop: dict) -> list:
    t = prop["type"]
    return t if isinstance(t, list) else [t]


def test_types_and_nullability_follow_dd(dd_text, schema):
    dd = parse_dd(dd_text)
    for table in TABLES:
        for row in dd[table]:
            if not row["filled_by"].startswith("LLM"):
                continue
            prop = schema_props(schema, table)[row["name"]]
            key = (table, row["name"])
            want_null = key not in NON_NULLABLE
            assert ("null" in type_names(prop)) == want_null, key
            base = [t for t in type_names(prop) if t != "null"]
            if row["type"] == "list of text":
                assert base == ["array"], key
                assert prop["items"]["type"] == "string", key
                continue
            want, extra = SCHEMA_TYPES[row["type"]]
            assert base == [want], key
            for k, v in extra.items():
                assert prop[k] == v, key
            if "enum" in prop and want_null:
                assert None in prop["enum"], key


def test_quote_fields_have_min_length(schema):
    assert schema_props(schema, "requirements")["evidence_quote"]["minLength"] == 1
    assert schema_props(schema, "evidence")["quote"]["minLength"] == 1


def test_no_person_or_staff_fields_anywhere(schema):
    names = set()

    def walk(node):
        if isinstance(node, dict):
            names.update(node.get("properties", {}))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
    bad = [n for n in names if re.search(r"name|staff|person|direct|individual", n)]
    assert bad == []


EVIDENCE_FIELDS = {
    "open_date",
    "close_date",
    "intake_type",
    "funding_min",
    "funding_max",
    "funding_basis",
    "application_method",
    "application_contact",
    "administering_agency",
    "contact_email",
    "contact_phone",
    "mailing_address",
    "contact_page_url",
    "eligible_applicants",
    "title",
}


def test_evidence_field_enum_is_exactly_the_approved_set(dd_text, schema):
    dd = parse_dd(dd_text)
    real = {r["name"] for t in ("opportunities", "states") for r in dd[t]}
    fields = schema_props(schema, "evidence")["field"]["enum"]
    assert len(fields) == len(set(fields)) == len(EVIDENCE_FIELDS) == 15
    assert set(fields) == EVIDENCE_FIELDS
    assert EVIDENCE_FIELDS <= real


def test_root_properties_are_exactly_the_five_keys(schema):
    assert set(schema["properties"]) == set(TOP_KEY.values())
    assert schema["additionalProperties"] is False


def test_every_dd_vocabulary_list_entry_is_enforced(dd_text, conn, schema):
    listed = parse_vocab_list(dd_text)
    assert set(listed) == {"eligible_applicants", "intake_type", "kind"}
    dd = parse_dd(dd_text)
    for name in listed:
        cols = [(t, name) for t in TABLES if any(r["name"] == name for r in dd[t])]
        assert cols, f"DD vocabulary {name} maps to no column"
        for table, col in cols:
            assert ddl_vocab(conn, table, col), f"{table}.{col}: no CHECK"
            if any(
                r["name"] == col and r["filled_by"].startswith("LLM") for r in dd[table]
            ):
                assert "enum" in (
                    schema_props(schema, table)[col].get("items")
                    or schema_props(schema, table)[col]
                ), f"{table}.{col}: no schema enum"


def test_check_allowed_sets_equal_dd_exactly(dd_text, conn):
    for (table, col), values in dd_vocab(dd_text).items():
        assert ddl_vocab(conn, table, col) == values, f"{table}.{col}"


def test_schema_enum_sets_equal_dd_exactly(dd_text, schema):
    vocab = dd_vocab(dd_text)
    for table, col in SCHEMA_VOCAB:
        assert enum_values(schema_props(schema, table)[col]) == vocab[(table, col)], (
            f"{table}.{col}"
        )
