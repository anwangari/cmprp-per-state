"""Stable IDs: matching grants and rules to the last release. Synthetic titles."""

from datetime import date
from itertools import permutations

import pytest

from cmprp.ids import (
    OldGrant,
    OldRule,
    RuleKey,
    match_grants,
    match_rules,
    new_id,
)

RELEASE = date(2026, 2, 1)
EARLIER = date(2026, 1, 1)
URL = "https://example.org/page"
WV = [
    (
        "Option 1: An individual nursing facility applies for CMP grant funds for "
        "training and/or education of its own staff and/or residents."
    ),
    (
        "two (2) or more nursing facilities would like to apply jointly for funding "
        "of education and/or training"
    ),
    (
        "Option 2: An outside agency applies for grant funds for staff training "
        "and/or education to benefit multiple nursing facilities."
    ),
]


def old(title, key=None, url=URL, status=None):
    return OldGrant(key or f"id of {title}", title, EARLIER, url, status)


def match(previous, titles, url=URL, abb="KY"):
    """Title -> (ID, status), after checking every order gives the same result."""
    grants = titles if isinstance(titles, dict) else dict.fromkeys(titles, url)
    found = match_grants(abb, grants, previous, RELEASE)
    for order in permutations(grants.items()):
        for before in permutations(previous):
            assert match_grants(abb, dict(order), list(before), RELEASE) == found
    ids = [grant.opportunity_id for grant in found.values()]
    assert len(set(ids)) == len(ids)
    kept = {grant.opportunity_id for grant in previous}
    for title, grant in found.items():
        is_kept = grant.opportunity_id in kept
        assert grant.first_seen == (EARLIER if is_kept else RELEASE), title
    return {t: (g.opportunity_id, g.review_status) for t, g in found.items()}


def fresh(title, abb="KY"):
    return new_id(set(), abb, title.casefold())


# Step 1: same title


@pytest.mark.parametrize("status", [None, "auto_passed", "flagged", "human_verified"])
@pytest.mark.parametrize(
    "title",
    ["Staff Training Grant", " staff\u00a0TRAINING: grant!", "Staff-training grant"],
)
def test_same_title_keeps_id_and_status(title, status):
    previous = [old("Staff Training Grant", "a", status=status)]
    assert match(previous, [title], url="https://example.org/moved") == {
        title: ("a", status)
    }


def test_exact_title_wins_over_a_punctuation_variant():
    previous = [old("Grant A-B", "a"), old("Grant A/B", "b")]
    assert match(previous, ["Grant A/B", "Grant A-B"]) == {
        "Grant A-B": ("a", None),
        "Grant A/B": ("b", None),
    }


def test_unclear_punctuation_variants_get_new_flagged_ids():
    previous = [old("Grant A-B", "a"), old("Grant A/B", "b")]
    got = match(previous, ["Grant A:B", "Grant A;B"])
    assert got == {t: (fresh(t), "flagged") for t in got}


def test_title_made_of_symbols_does_not_match_another():
    previous = [old("***", "a"), old("Staff Training Grant", "b")]
    assert match(previous, ["***", "+++"]) == {
        "***": ("a", None),
        # The only grants left share a page: step 3.
        "+++": ("b", "flagged"),
    }


def test_two_grants_swap_order():
    assert match([old("Fans", "a"), old("Training", "b")], ["Training", "Fans"]) == {
        "Fans": ("a", None),
        "Training": ("b", None),
    }


def test_wv_grants_are_unchanged():
    assert match([old(t) for t in WV], WV, abb="WV") == {
        t: (f"id of {t}", None) for t in WV
    }


# Step 2: a clear match


@pytest.mark.parametrize("status", [None, "auto_passed", "flagged"])
def test_added_or_dropped_words_keep_id_and_status(status):
    longer = "Nursing Home Staff Training Grant"  # 3 of 5 words: exactly 60%
    shorter = "Staff Training Grant"
    for before, after in ((shorter, longer), (longer, shorter)):
        previous = [old(before, "a", status=status), old("Fans", "b")]
        got = match(previous, [after, "Fans"], url="https://example.org/moved")
        assert got[after] == ("a", status)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("CMP Grant Application Spring 2026", "CMP Grant Application Fall 2026"),
        ("Nursing Home Staff Training Grant", "Nursing Home Resident Training Grant"),
        ("Nursing Home Grant Phase II", "Nursing Home Grant Phase III"),
    ],
)
def test_swapped_word_keeps_id_but_is_flagged(before, after):
    previous = [old(before, "a", status="auto_passed"), old("Fans", "b")]
    assert match(previous, [after, "Other"])[after] == ("a", "flagged")


def test_two_equal_candidates_are_not_a_clear_match():
    previous = [old("Staff Training Grant East", "a"), old("Staff Training Grant West")]
    title = "Staff Training Grant"
    assert match(previous, [title]) == {title: (fresh(title), "flagged")}


# Step 3: one left on each side


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("CMP Grant Program FY2026", "CMP Grant Program FY2027"),
        ("CMP Grant Program 2026", "CMP Grant Program"),
        ("CMP Grant Round 1", "CMP Grant Round 2"),
    ],
)
def test_other_number_is_kept_only_with_a_flag(before, after):
    previous = [old(before, "a", status="human_verified")]
    assert match(previous, [after], url="https://example.org/2") == {
        after: ("a", "flagged")
    }


@pytest.mark.parametrize(
    ("before", "after", "url", "kept"),
    [
        ("Alpha", "Beta", URL, True),
        ("Alpha", "Beta", "https://example.org/2", False),
        ("a b c d e f", "a b c g h i j", "https://example.org/2", True),  # 3 of 10
        ("a b c d e f", "a b g h i", "https://example.org/2", False),  # 2 of 9
    ],
)
def test_last_pair_needs_the_same_page_or_shared_words(before, after, url, kept):
    expected = ("a", "flagged") if kept else (fresh(after), None)
    assert match([old(before, "a")], [after], url=url) == {after: expected}


def test_blank_page_is_not_the_same_page():
    assert match([old("Alpha", "a", url=None)], {"Beta": None}) == {
        "Beta": (fresh("Beta"), None)
    }


# Step 4: unclear


def test_split_grant_gets_new_flagged_ids():
    previous = [old("Staff Training and Resident Care Grant", "a")]
    got = match(previous, ["Staff Training Grant", "Resident Care Grant"])
    assert got == {t: (fresh(t), "flagged") for t in got}


def test_merged_grants_get_a_new_flagged_id():
    previous = [old("Staff Training Grant"), old("Resident Care Grant")]
    title = "Staff Training and Resident Care Grant"
    assert match(previous, [title]) == {title: (fresh(title), "flagged")}


def test_two_years_at_once_get_new_flagged_ids():
    previous = [old("CMP Grant Program 2025"), old("CMP Grant Program 2026")]
    got = match(previous, ["CMP Grant Program 2027", "CMP Grant Program 2028"])
    assert got == {t: (fresh(t), "flagged") for t in got}


def test_single_weak_candidate_is_flagged_when_others_are_left():
    previous = [old("Staff Training Grant"), old("Fans")]
    got = match(previous, ["Resident Training Grant", "Vaccines"])
    assert got == {
        "Resident Training Grant": (fresh("Resident Training Grant"), "flagged"),
        "Vaccines": (fresh("Vaccines"), None),
    }


# Step 5: new and removed grants


def test_new_grant_beside_a_kept_one():
    got = match([old("Fans", "a")], ["Fans", "Staff Training"])
    assert got == {
        "Fans": ("a", None),
        "Staff Training": (fresh("Staff Training"), None),
    }


def test_first_release_and_removed_grants():
    assert match([], ["Fans"]) == {"Fans": (fresh("Fans"), None)}
    assert match([old("Fans", "a"), old("Beds", "b")], ["Fans"]) == {
        "Fans": ("a", None)
    }
    assert match([old("Fans", "a")], []) == {}


def test_new_grant_with_a_renamed_grants_old_title_gets_its_own_id():
    first = fresh("Staff Training Grant")
    renamed = "Nursing Home Staff Training Grant"
    assert match([old("Staff Training Grant", first)], [renamed]) == {
        renamed: (first, None)
    }
    got = match([old(renamed, first)], [renamed, "Staff Training Grant"])
    assert got[renamed] == (first, None)
    other = got["Staff Training Grant"][0]
    assert other == new_id({first}, "KY", "staff training grant")
    assert other != first


def test_new_id_counts_past_every_taken_id():
    first = new_id(set(), "KY", "fans")
    second = new_id({first}, "KY", "fans")
    third = new_id({first, second}, "KY", "fans")
    assert len({first, second, third}) == 3
    assert new_id({first, second}, "KY", "fans") == third


# Rules


def rules(previous, wanted):
    """Sentence -> ID for rules of one grant and kind, in every order."""
    keys = {RuleKey("g", "budget_rule", text): set(q) for text, q in wanted.items()}
    found = match_rules(keys, previous)
    for order in permutations(keys.items()):
        for before in permutations(previous):
            assert match_rules(dict(order), list(before)) == found
    assert len(set(found.values())) == len(found)
    return {key.requirement: value for key, value in found.items()}


def old_rule(key, text, quote, owner="g", kind="budget_rule"):
    return OldRule(key, RuleKey(owner, kind, text), quote)


def fresh_rule(text):
    return new_id(set(), "g", "budget_rule", text)


def test_same_sentence_keeps_the_id_whatever_the_quote():
    assert rules([old_rule("r", "S1", "q1")], {"S1": ["q2"]}) == {"S1": "r"}


def test_same_quote_keeps_the_id_of_a_reworded_rule():
    assert rules([old_rule("r", "S1", "A  budget")], {"S2": ["a budget"]}) == {
        "S2": "r"
    }


def test_rule_with_a_new_sentence_and_quote_is_new():
    assert rules([old_rule("r", "S1", "q1")], {"S2": ["q2"]}) == {
        "S2": fresh_rule("S2")
    }


def test_quote_shared_by_two_rules_decides_nothing():
    two_old = [old_rule("r1", "S1", "q"), old_rule("r2", "S2", "q")]
    assert rules(two_old, {"S1": ["q"], "S3": ["q"]}) == {
        "S1": "r1",
        "S3": fresh_rule("S3"),
    }
    assert rules(two_old, {"S3": ["q"]}) == {"S3": fresh_rule("S3")}
    assert rules([old_rule("r", "S1", "q")], {"S2": ["q"], "S3": ["q"]}) == {
        "S2": fresh_rule("S2"),
        "S3": fresh_rule("S3"),
    }


def test_repeated_rule_whose_quotes_point_to_two_old_rules_is_new():
    previous = [old_rule("r1", "S1", "q1"), old_rule("r2", "S2", "q2")]
    assert rules(previous, {"S3": ["q1", "q2"]}) == {"S3": fresh_rule("S3")}


def test_old_rule_is_used_once():
    previous = [old_rule("r", "S1", "q1")]
    assert rules(previous, {"S1": ["q2"], "S2": ["q1"]}) == {
        "S1": "r",
        "S2": fresh_rule("S2"),
    }


@pytest.mark.parametrize("blank", [None, "", " "])
def test_blank_quotes_do_not_match(blank):
    assert rules([old_rule("r", "S1", blank)], {"S2": [blank]}) == {
        "S2": fresh_rule("S2")
    }


@pytest.mark.parametrize("other", [{"owner": "h"}, {"kind": "other"}])
def test_rules_match_only_within_owner_and_kind(other):
    assert rules([old_rule("r", "S1", "q", **other)], {"S1": ["q"]}) == {
        "S1": fresh_rule("S1")
    }


def test_new_rule_with_a_reworded_rules_old_sentence_gets_its_own_id():
    first = fresh_rule("S1")
    got = rules([old_rule(first, "S2", "q1")], {"S2": ["q1"], "S1": ["q2"]})
    assert got == {"S2": first, "S1": new_id({first}, "g", "budget_rule", "S1")}


def test_two_new_rules_never_share_an_id():
    # The second sentence is what the first one's counter would hash.
    first, second = "S", "S\x1f2"
    assert fresh_rule(second) == new_id({fresh_rule(first)}, "g", "budget_rule", first)
    previous = [old_rule(fresh_rule(first), "S1", "q1")]
    got = rules(previous, {first: ["q2"], second: ["q3"]})
    assert got[first] == fresh_rule(second)
