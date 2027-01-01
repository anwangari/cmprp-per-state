"""Stable IDs: match grants and rules to the last release. No file access."""

import hashlib
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable
from datetime import date
from typing import NamedTuple

CLEAR = 0.6  # share of words that makes a clear match
POSSIBLE = 0.3  # share of words that makes a match worth a person's look


class OldGrant(NamedTuple):
    opportunity_id: str
    title: str
    first_seen: date
    source_url: str | None
    review_status: str | None


class GrantID(NamedTuple):
    opportunity_id: str
    first_seen: date
    review_status: str | None


class RuleKey(NamedTuple):
    owner: str  # opportunity ID, else state code
    kind: str
    requirement: str


class OldRule(NamedTuple):
    requirement_id: str
    key: RuleKey
    quote: str | None


def normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def new_id(taken: set[str], *parts: str) -> str:
    """Hash of the parts, with a counter added when that ID is taken."""
    key, count = _hash(*parts), 1
    while key in taken:
        count += 1
        key = _hash(*parts, str(count))
    return key


def _hash(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:16]


# Comparing titles


def _words(title: str) -> list[str]:
    return re.findall(r"[^\W_]+", normalize(title))


def _numbers(title: str) -> list[str]:
    return sorted(re.findall(r"\d+", normalize(title)))


def _shared(a: str, b: str) -> float:
    """Shared words divided by all words in either title."""
    left, right = set(_words(a)), set(_words(b))
    return len(left & right) / len(left | right) if left and right else 0.0


def _same_title(a: str, b: str) -> bool:
    return normalize(a) == normalize(b)


def _same_words(a: str, b: str) -> bool:
    return bool(_words(a)) and _words(a) == _words(b)


def _clear(a: str, b: str) -> bool:
    return _shared(a, b) >= CLEAR and _numbers(a) == _numbers(b)


def _swaps_words(a: str, b: str) -> bool:
    """Each title has a word the other lacks: "Spring" and "Fall" may be two grants."""
    left, right = set(_words(a)), set(_words(b))
    return bool(left - right and right - left)


# Matching grants


def _only_matches(
    titles: list[str], old: list[OldGrant], same: Callable[[str, str], bool]
) -> dict[str, OldGrant]:
    """Pairs in which each side is the other's only match."""
    hits = {title: [g for g in old if same(title, g.title)] for title in titles}
    return {
        title: found[0]
        for title, found in hits.items()
        if len(found) == 1 and sum(found[0] in other for other in hits.values()) == 1
    }


def _may_be_same(title: str, url: str | None, old: OldGrant) -> bool:
    same_page = url is not None and url == old.source_url
    return same_page or _shared(title, old.title) >= POSSIBLE


def match_grants(
    state_abb: str,
    grants: dict[str, str | None],
    previous: list[OldGrant],
    release: date,
) -> dict[str, GrantID]:
    """ID of each grant of one state. `grants` maps title to source URL."""
    pairs: dict[str, OldGrant] = {}
    titles, old = list(grants), previous
    for same in (_same_title, _same_words, _clear):
        pairs |= _only_matches(titles, old, same)
        titles = [title for title in grants if title not in pairs]
        old = [grant for grant in previous if grant not in pairs.values()]
    flagged = {title for title, g in pairs.items() if _swaps_words(title, g.title)}
    if len(titles) == len(old) == 1 and _may_be_same(
        titles[0], grants[titles[0]], old[0]
    ):
        pairs[titles[0]] = old[0]
        flagged.add(titles[0])
    taken = {grant.opportunity_id for grant in previous}
    found = {}
    for title in sorted(grants):
        if title in pairs:
            match = pairs[title]
            grant = GrantID(match.opportunity_id, match.first_seen, match.review_status)
            unclear = title in flagged
        else:
            key = new_id(taken, state_abb, normalize(title))
            taken.add(key)
            grant = GrantID(key, release, None)
            unclear = any(_shared(title, g.title) >= POSSIBLE for g in old)
        found[title] = grant._replace(review_status="flagged") if unclear else grant
    return found


# Matching rules


def match_rules(
    rules: dict[RuleKey, set[str | None]], previous: list[OldRule]
) -> dict[RuleKey, str]:
    """ID of each rule. `rules` maps a rule to every quote found for it."""
    old_keys = {rule.key: rule.requirement_id for rule in previous}
    found = {key: old_keys[key] for key in rules if key in old_keys}
    used, taken = set(found.values()), {rule.requirement_id for rule in previous}
    by_quote = _by_quote(rules, previous)
    for key in sorted(rules.keys() - found.keys()):
        ids = by_quote[key]
        reuse = len(ids) == 1 and not ids & used
        found[key] = ids.pop() if reuse else new_id(taken, *key)
        taken.add(found[key])
    return found


def _by_quote(
    rules: dict[RuleKey, set[str | None]], previous: list[OldRule]
) -> dict[RuleKey, set[str]]:
    """Old IDs each rule reaches through a quote only it and one old rule have."""
    old, new = defaultdict(set), defaultdict(set)
    for rule in previous:
        quote = normalize(rule.quote or "")
        old[rule.key.owner, rule.key.kind, quote].add(rule.requirement_id)
    for key, quotes in rules.items():
        for quote in quotes:
            new[key.owner, key.kind, normalize(quote or "")].add(key)
    reached = defaultdict(set)
    for place, keys in new.items():
        ids = old.get(place, set())
        if place[-1] and len(keys) == len(ids) == 1:
            reached[next(iter(keys))] |= ids
    return reached
