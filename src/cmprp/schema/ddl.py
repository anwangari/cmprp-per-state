"""Generate DuckDB tables from the numbered sections of the data dictionary."""

import re
from typing import NamedTuple

_TYPES = {
    "text": "VARCHAR",
    "list of text": "VARCHAR[]",
    "date": "DATE",
    "number (USD)": "DECIMAL(14,2)",
    "integer": "INTEGER",
    "boolean": "BOOLEAN",
}
KEYS = {
    "opportunities": "opportunity_id",
    "requirements": "requirement_id",
    "states": "state_abb",
    "federal_caps": "category",
    "evidence": None,
}
_VOCAB = {
    "opportunities": (
        "eligible_applicants",
        "intake_type",
        "open_date_basis",
        "close_date_basis",
        "status",
        "funding_basis",
        "funding_source",
        "application_method",
        "review_status",
    ),
    "requirements": ("scope", "kind"),
    "states": ("fetch_status",),
}


class Column(NamedTuple):
    kind: str  # DuckDB type
    values: list[str] | None  # the fixed list, if it has one
    meaning: str


def _columns(body: str) -> dict[str, tuple[str, str]]:
    columns = {}
    for line in body.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if cells[0] == "Column" or cells[0].startswith("---"):
            continue
        if len(cells) != 4 or not re.fullmatch(r"`[a-z_][a-z_0-9]*`", cells[0]):
            raise ValueError(f"Invalid dictionary row: {line}")
        name, kind, _, meaning = cells
        name = name.strip("`")
        if name in columns or kind not in _TYPES:
            raise ValueError(f"Duplicate column or unknown type: {name} {kind}")
        columns[name] = (_TYPES[kind], meaning)
    return columns


def _values(text: str) -> list[str]:
    # Only vocabulary tokens, excluding file references such as manifest.json.
    return re.findall(r"`([\w-]+)`", text)


def _vocabulary(table, columns, listed):
    result = {}
    for name in _VOCAB.get(table, ()):
        if name not in columns:
            raise ValueError(f"Missing vocabulary column: {table}.{name}")
        meaning = columns[name][1]
        if name == "close_date_basis" and meaning.startswith("Same"):
            if meaning.rstrip(".") != "Same, for `close_date`":
                raise ValueError(f"Unknown vocabulary reference: {meaning}")
            meaning = columns["open_date_basis"][1]
        inline = _values(meaning)
        values = listed.get(name, inline)
        if not values or (inline and set(inline) != set(values)):
            raise ValueError(f"Missing or inconsistent vocabulary: {table}.{name}")
        result[name] = values
    return result


def _check(name: str, kind: str, values: list[str] | None) -> str:
    if name == "state_abb":
        return f" CHECK (regexp_full_match({name}, '[A-Z]{{2}}'))"
    if not values:
        return ""
    literals = ", ".join(f"'{value}'" for value in values)
    if kind == "VARCHAR[]":
        # list_has_all ignores NULL elements. Count only non-NULL entries.
        return (
            f" CHECK (list_has_all([{literals}], {name}) AND "
            f"len({name}) = list_aggregate({name}, 'count'))"
        )
    return f" CHECK ({name} IN ({literals}))"


def _table(table, columns, listed):
    key = KEYS[table]
    if not columns or (key and key not in columns):
        raise ValueError(f"Missing columns or primary key: {table}")
    vocab = _vocabulary(table, columns, listed)
    definitions = []
    for name, (kind, _) in columns.items():
        primary = " PRIMARY KEY" if name == key else ""
        check = _check(name, kind, vocab.get(name))
        definitions.append(f"    {name} {kind}{primary}{check}")
    return f"CREATE TABLE IF NOT EXISTS {table} (\n" + ",\n".join(definitions) + "\n);"


def _parse(dictionary: str) -> tuple[dict, dict[str, list[str]]]:
    """The columns of each table, and the listed vocabularies."""
    tables = {}
    listed = {}
    for section in re.split(r"^## ", dictionary, flags=re.MULTILINE):
        heading, _, body = section.partition("\n")
        if match := re.fullmatch(r"\d+\. `(\w+)`", heading):
            name = match[1]
            if name in tables:
                raise ValueError(f"Duplicate table: {name}")
            tables[name] = _columns(body)
        elif heading.startswith("Vocabularies"):
            for name, text in re.findall(r"^- `(\w+)`: (.+)$", body, re.MULTILINE):
                if name in listed:
                    raise ValueError(f"Duplicate vocabulary: {name}")
                listed[name] = _values(text)
    if tables.keys() != KEYS.keys():
        raise ValueError("Dictionary tables do not match the primary key mapping")
    return tables, listed


def read_columns(dictionary: str) -> dict[str, dict[str, Column]]:
    """Every column of every table, in source order."""
    tables, listed = _parse(dictionary)
    result = {}
    for table, columns in tables.items():
        vocab = _vocabulary(table, columns, listed)
        result[table] = {
            name: Column(kind, vocab.get(name), meaning)
            for name, (kind, meaning) in columns.items()
        }
    return result


def generate_ddl(dictionary: str) -> str:
    """Render the current dictionary in source order, before executing any SQL."""
    tables, listed = _parse(dictionary)
    return "\n\n".join(_table(name, cols, listed) for name, cols in tables.items())
