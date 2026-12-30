"""Behavioural vocabulary checks, driven from the parsed DD, not from literals."""

import itertools
import json
from unittest.mock import Mock

import duckdb
import pytest
from jsonschema import Draft202012Validator
from test_schema_contract import (
    DD_PATH,
    FIX_DOC,
    SCHEMA_VOCAB,
    STATE_ABB_TABLES,
    dd_vocab,
)

from cmprp.schema import create_tables, load_extraction_schema

BAD = "zz_not_in_vocabulary"
PK = {"opportunities": "opportunity_id", "requirements": "requirement_id"}
DD_VOCAB = dd_vocab(DD_PATH.read_text())
CASES = sorted(DD_VOCAB)


def fresh():
    c = duckdb.connect(":memory:")
    create_tables(c)
    return c


COUNTER = itertools.count()


def insert(conn, table, col, value):
    n = next(COUNTER)
    row = {col: value}
    if table in PK:
        row[PK[table]] = f"id{n}"
    if table == "states":
        row["state_abb"] = "KY"
    if table == "opportunities":
        row["state_abb"] = "KY"
    if table == "requirements":
        row["state_abb"] = "US"
    if col == "state_abb":
        row["state_abb"] = value
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(row.values()))


def wrap(col, v):
    return [v] if col == "eligible_applicants" else v


@pytest.mark.parametrize(("table", "col"), CASES)
def test_ddl_accepts_every_dd_value_and_rejects_others(table, col):
    assert DD_VOCAB[(table, col)]
    for value in sorted(DD_VOCAB[(table, col)]):
        insert(fresh(), table, col, wrap(col, value))
    with pytest.raises(duckdb.ConstraintException):
        insert(fresh(), table, col, wrap(col, BAD))


@pytest.mark.parametrize("table", ["opportunities"])
def test_eligible_applicants_rejects_null_element_but_column_nullable(table):
    ok = min(DD_VOCAB[(table, "eligible_applicants")])
    with pytest.raises(duckdb.ConstraintException):
        insert(fresh(), table, "eligible_applicants", [ok, None])
    with pytest.raises(duckdb.ConstraintException):
        insert(fresh(), table, "eligible_applicants", [None])
    insert(fresh(), table, "eligible_applicants", None)
    insert(fresh(), table, "eligible_applicants", [])


@pytest.mark.parametrize("table", STATE_ABB_TABLES)
@pytest.mark.parametrize("bad", ["1?", "ky", "K", "KEN", "K1", "", "K "])
def test_state_abb_rejects(table, bad):
    with pytest.raises(duckdb.ConstraintException):
        insert(fresh(), table, "state_abb", bad)


@pytest.mark.parametrize("table", STATE_ABB_TABLES)
@pytest.mark.parametrize("good", ["KY", "US", "DC"])
def test_state_abb_accepts(table, good):
    insert(fresh(), table, "state_abb", good)


@pytest.mark.parametrize(("table", "col"), CASES)
def test_create_tables_tracks_dictionary_edits(table, col, monkeypatch):
    path = Mock(spec=type(DD_PATH))
    monkeypatch.setattr("cmprp.schema._DICTIONARY", path)
    original = DD_PATH.read_text()
    removed = min(DD_VOCAB[table, col])
    path.read_text.return_value = original
    insert(fresh(), table, col, wrap(col, removed))

    path.read_text.return_value = original.replace(f"`{removed}`", f"`{BAD}`")
    insert(fresh(), table, col, wrap(col, BAD))
    with pytest.raises(duckdb.ConstraintException):
        insert(fresh(), table, col, wrap(col, removed))


def schema_errors(doc):
    return list(Draft202012Validator(load_extraction_schema()).iter_errors(doc))


def with_value(table, col, value):
    doc = json.loads(FIX_DOC.read_text())
    doc[table][0][col] = value
    return doc


@pytest.mark.parametrize(("table", "col"), sorted(SCHEMA_VOCAB))
def test_schema_accepts_every_dd_value_and_rejects_others(table, col):
    for value in sorted(DD_VOCAB[(table, col)]):
        assert schema_errors(with_value(table, col, wrap(col, value))) == []
    assert schema_errors(with_value(table, col, wrap(col, BAD)))
