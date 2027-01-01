import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from cmprp.schema import load_extraction_schema

FIX = Path(__file__).parent / "fixtures" / "schema"


def load(name: str) -> dict:
    return json.loads((FIX / name).read_text())


def errors(doc: dict) -> list:
    return list(Draft202012Validator(load_extraction_schema()).iter_errors(doc))


def test_schema_is_valid_draft_2020_12():
    schema = load_extraction_schema()
    Draft202012Validator.check_schema(schema)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"


@pytest.mark.parametrize("name", ["valid_page.json", "valid_no_grant.json"])
def test_valid_samples_pass(name):
    assert errors(load(name)) == []


def test_valid_sample_shape():
    doc = load("valid_page.json")
    assert len(doc["opportunities"]) == 2
    assert len(doc["requirements"]) == 1
    nulls = [v for v in doc["opportunities"][1].values() if v is None]
    assert len(nulls) == 8


@pytest.mark.parametrize(
    ("name", "validator", "path"),
    [
        ("invalid_bad_enum.json", "enum", ["opportunities", 0, "intake_type"]),
        ("invalid_missing_required.json", "required", ["opportunities", 0]),
        ("invalid_extra_field.json", "additionalProperties", ["opportunities", 0]),
        ("invalid_wrong_type.json", "type", ["opportunities", 0, "funding_min"]),
    ],
)
def test_invalid_samples_fail_with_named_error(name, validator, path):
    errs = errors(load(name))
    assert [(e.validator, list(e.absolute_path)) for e in errs] == [(validator, path)]


def test_missing_required_names_the_key():
    (err,) = errors(load("invalid_missing_required.json"))
    assert "funding_basis" in err.message


def test_extra_field_names_the_key():
    (err,) = errors(load("invalid_extra_field.json"))
    assert "opportunity_id" in err.message


def test_federal_caps_sample_passes():
    doc = load("valid_no_grant.json")
    doc["federal_caps"] = [
        {
            "category": "Resident and family councils",
            "cap_per_facility_per_year": 5000,
            "multi_year_max": None,
            "max_duration_months": 12,
        }
    ]
    assert errors(doc) == []


def test_top_level_keys_required_and_closed():
    doc = load("valid_no_grant.json")
    for key in list(doc):
        bad = {k: v for k, v in doc.items() if k != key}
        assert [e.validator for e in errors(bad)] == ["required"]
    assert [e.validator for e in errors({**doc, "extra": 1})] == [
        "additionalProperties"
    ]


@pytest.mark.parametrize(
    "path",
    [
        ["opportunities", 0, "title"],
        ["requirements", 0, "kind"],
        ["requirements", 0, "requirement"],
        ["requirements", 0, "evidence_quote"],
        ["evidence", 0, "field"],
        ["evidence", 0, "quote"],
    ],
)
def test_non_nullable_fields_reject_null(path):
    doc = load("valid_page.json")
    node = doc
    for p in path[:-1]:
        node = node[p]
    node[path[-1]] = None
    assert errors(doc)


def test_federal_category_not_nullable_but_free_text():
    doc = load("valid_no_grant.json")
    cap = {
        "category": "Any new category CMS invents",
        "cap_per_facility_per_year": None,
        "multi_year_max": None,
        "max_duration_months": None,
    }
    doc["federal_caps"] = [cap]
    assert errors(doc) == []
    cap["category"] = None
    assert errors(doc)


def test_nullable_fields_accept_null_everywhere():
    doc = load("valid_page.json")
    for key in doc["state"]:
        doc["state"][key] = None
    assert errors(doc) == []


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["evidence"][0].update(quote=""),
        lambda d: d["requirements"][0].update(evidence_quote=""),
        lambda d: d["evidence"][0].update(field="open_date_basis"),
        lambda d: d["requirements"][0].update(kind="bogus"),
        lambda d: d["opportunities"][0].update(eligible_applicants=["bogus"]),
        lambda d: d["opportunities"][0].update(funding_basis="county"),
        lambda d: d["opportunities"][0].update(application_method="fax"),
        lambda d: d["opportunities"][0].update(funding_max=-1),
        lambda d: d["opportunities"][0].update(eligible_applicants="nonprofit"),
        lambda d: d["state"].update(name="Jane Doe"),
        lambda d: d["state"].pop("contact_email"),
        lambda d: d["requirements"][0].pop("opportunity_indexes"),
        lambda d: d["evidence"][0].pop("opportunity_indexes"),
        lambda d: d["requirements"][0].update(opportunity_indexes=[-1]),
        lambda d: d["evidence"][0].update(opportunity_indexes=[-1]),
        lambda d: d["requirements"][0].update(opportunity_indexes=["0"]),
        lambda d: d["evidence"][0].update(opportunity_indexes=[0.5]),
        lambda d: d["evidence"][0].update(opportunity_indexes=[True]),
        lambda d: d["evidence"][0].update(opportunity_indexes=[None]),
        lambda d: d["evidence"][0].update(opportunity_indexes=None),
        lambda d: d["requirements"][0].update(opportunity_indexes=0),
    ],
)
def test_more_invalid_cases(mutate):
    doc = copy.deepcopy(load("valid_page.json"))
    mutate(doc)
    assert errors(doc)


@pytest.mark.parametrize("key", ["requirements", "evidence"])
@pytest.mark.parametrize("indexes", [[], [0], [1], [0, 1]])
def test_opportunity_indexes_is_a_list_of_positions(key, indexes):
    doc = load("valid_page.json")
    doc[key][0]["opportunity_indexes"] = indexes
    assert errors(doc) == []


@pytest.mark.parametrize("key", ["requirements", "evidence"])
def test_opportunity_indexes_uses_only_basic_keywords(key):
    # Strict-output providers may reject others, such as uniqueItems.
    node = load_extraction_schema()["properties"][key]["items"]
    spec = node["properties"]["opportunity_indexes"]
    assert set(spec) | set(spec["items"]) <= {"type", "items", "minimum", "description"}


def test_federal_caps_negative_and_float_months_rejected():
    doc = load("valid_no_grant.json")
    doc["federal_caps"] = [
        {
            "category": "x",
            "cap_per_facility_per_year": -5,
            "multi_year_max": None,
            "max_duration_months": 1.5,
        }
    ]
    assert len(errors(doc)) == 2
