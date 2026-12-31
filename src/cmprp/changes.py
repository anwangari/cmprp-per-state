"""What changed since the last release, as rows, CSV and Atom. No file access."""

import csv
import io
import re
import uuid
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Iterator
from datetime import date
from itertools import groupby
from typing import Any, NamedTuple
from urllib.parse import quote

KINDS = ("new", "removed", "closed", "modified")
NOT_COMPARED = {
    "opportunity_id",
    "state_abb",
    "state_name",
    "first_seen",
    "last_checked",
    "last_changed",
    "extracted_by",
    "review_status",
}
# Their old value may be a personal detail that this release corrects.
OLD_NOT_SHOWN = {"application_contact", "evidence_quote"}
AUTHOR = "CMPRP open dataset"
ATOM = "http://www.w3.org/2005/Atom"
# A fixed namespace: entry IDs must not depend on where the feed is published.
FEED_ID = uuid.uuid5(uuid.NAMESPACE_URL, "cmprp-open-dataset/changes")
_NOT_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


class Tables(NamedTuple):
    """The parts of one release that are compared, by ID."""

    grants: dict[str, dict[str, Any]]
    rules: dict[str, dict[str, Any]]
    state_names: dict[str, str]


class Change(NamedTuple):
    release_date: str
    table: str
    change: str
    state_abb: str
    opportunity_id: str = ""
    requirement_id: str = ""
    title: str = ""
    field: str = ""
    old_value: str = ""
    new_value: str = ""


# Comparing


def _text(value: Any) -> str:
    """The value as written to the file. Lists are sorted: their order means nothing."""
    if value is None:
        return ""
    return "|".join(sorted(value)) if isinstance(value, list) else str(value)


def _grant_changes(old: Tables, new: Tables, release: date) -> Iterator[Change]:
    for key in old.grants.keys() | new.grants.keys():
        before, after = old.grants.get(key), new.grants.get(key)
        row = after or before
        change = Change(
            release_date=release.isoformat(),
            table="opportunities",
            change="new" if before is None else "removed",
            state_abb=row["state_abb"],
            opportunity_id=key,
            title=row["title"],
        )
        if before is None or after is None:
            yield change
            continue
        for field in after.keys() - NOT_COMPARED:
            values = _text(before[field]), _text(after[field])
            if values[0] != values[1]:
                closed = field == "status" and values[1] == "closed"
                yield change._replace(
                    change="closed" if closed else "modified",
                    field=field,
                    old_value="" if field in OLD_NOT_SHOWN else values[0],
                    new_value=values[1],
                )


def _rule_changes(old: Tables, new: Tables, release: date) -> Iterator[Change]:
    for key in old.rules.keys() | new.rules.keys():
        before, after = old.rules.get(key), new.rules.get(key)
        row = after or before
        owner = row["opportunity_id"]
        if owner and not (owner in old.grants and owner in new.grants):
            continue  # the grant's own row says it
        change = Change(
            release_date=release.isoformat(),
            table="requirements",
            change="new" if before is None else "removed",
            state_abb=row["state_abb"],
            opportunity_id=owner or "",
            requirement_id=key,
            title=new.grants[owner]["title"] if owner else "",
        )
        if before is None or after is None:
            yield change
            continue
        quotes = _text(before["evidence_quote"]), _text(after["evidence_quote"])
        if quotes[0] != quotes[1]:
            yield change._replace(
                change="modified",
                field="evidence_quote",
                new_value=quotes[1],
            )


def _order(change: Change) -> tuple[str, ...]:
    return (
        change.state_abb,
        change.title,
        change.table,
        change.change,
        change.requirement_id,
        change.field,
        change.opportunity_id,
    )


def find_changes(old: Tables | None, new: Tables, release: date) -> list[Change]:
    """Every change since the last release. None: first release, nothing to compare."""
    if old is None:
        return []
    found = [*_grant_changes(old, new, release), *_rule_changes(old, new, release)]
    return sorted(found, key=_order)


def last_changed(
    old: Tables | None, new: Tables, changes: list[Change], release: date
) -> dict[str, date]:
    """The `last_changed` of each grant. A rule is not a field of its grant."""
    changed = {c.opportunity_id for c in changes if c.table == "opportunities"}
    before = old.grants if old else {}
    return {
        # A release made before this column was filled has no date to keep.
        key: (key not in changed and before.get(key, {}).get("last_changed")) or release
        for key in new.grants
    }


# Files


def to_csv(changes: list[Change]) -> str:
    text = io.StringIO(newline="")
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(Change._fields)
    writer.writerows(changes)
    return text.getvalue()


def _add(parent: ET.Element, tag: str, text: str = "", **attributes: str) -> ET.Element:
    element = ET.SubElement(parent, tag, attributes)
    element.text = _NOT_XML.sub("\ufffd", text)
    return element


def _head(parent: ET.Element, key: uuid.UUID, title: str, release: date) -> None:
    _add(parent, "id", key.urn)
    _add(parent, "title", title)
    _add(parent, "updated", f"{release.isoformat()}T00:00:00Z")


def link(url: str) -> str:
    """Keeps a normal URL as it is and escapes what a link may not hold."""
    return quote(url, safe="%/:?#[]@!$&'()*+,;=")


def _add_entry(
    feed: ET.Element, key: str, title: str, text: str, url: str | None, release: date
) -> None:
    entry = ET.SubElement(feed, "entry")
    _head(entry, uuid.uuid5(FEED_ID, f"{release.isoformat()}/{key}"), title, release)
    if url:
        _add(entry, "link", rel="alternate", href=link(url))
    _add(entry, "content", text, type="text")


def _line(change: Change) -> str:
    new = change.new_value
    if change.field in OLD_NOT_SHOWN:
        return f"{change.field}: " + (f"changed to {new}" if new else "removed")
    return f"{change.field}: {change.old_value or '(empty)'} → {new or '(empty)'}"


def _describe(changes: list[Change]) -> tuple[str, str]:
    """What happened to one grant, in a few words and in full."""
    grant = [c for c in changes if c.table == "opportunities"]
    rules = Counter(c.change for c in changes if c.table == "requirements")
    kinds = {c.change for c in grant}
    what = ", ".join(kind for kind in KINDS if kind in kinds) or "rules changed"
    lines = [_line(c) for c in grant if c.field]
    if "new" in kinds:
        lines.append("Not in the last release.")
    if "removed" in kinds:
        lines.append("In the last release, but not in this one.")
    if rules:
        counts = ", ".join(f"{rules[kind]} {kind}" for kind in KINDS if rules[kind])
        lines.append(f"Rules: {counts}.")
    return what, "\n".join(lines)


def _owner(change: Change) -> tuple[str, str, str]:
    return change.state_abb, change.title, change.opportunity_id


def to_feed(
    old: Tables | None, new: Tables, changes: list[Change], release: date
) -> str:
    """An Atom 1.0 feed with one entry per changed grant.

    Changed rules without a grant share one entry per state.
    """
    feed = ET.Element("feed", xmlns=ATOM)
    _head(feed, FEED_ID, f"{AUTHOR}: changes", release)
    _add(ET.SubElement(feed, "author"), "name", AUTHOR)
    if old is None:
        text = "This is the first release. Later releases list what changed."
        _add_entry(feed, "first-release", "First release", text, None, release)
        old = Tables({}, {}, {})
    names = {"US": "Federal"} | old.state_names | new.state_names
    for (abb, title, key), group in groupby(sorted(changes, key=_owner), key=_owner):
        found = list(group)
        what, text = _describe(found)
        if key:
            row = new.grants.get(key) or old.grants[key]
        else:
            title = "Rules not tied to one grant"
            rule = found[0].requirement_id
            row = new.rules.get(rule) or old.rules[rule]
        heading = f"{names.get(abb) or abb}: {title} ({what})"
        _add_entry(feed, key or abb, heading, text, row["source_url"], release)
    ET.indent(feed)
    body = ET.tostring(feed, encoding="unicode")
    return f'<?xml version="1.0" encoding="utf-8"?>\n{body}\n'
