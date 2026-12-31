"""Command line entry point."""

import argparse
import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .registry import Entry

# Library log lines stay off stderr: on failure it must hold one JSON object.
logging.getLogger("cmprp").addHandler(logging.NullHandler())

COMMANDS = (
    "fetch",
    "fetch-all",
    "extract",
    "build",
    "gate",
    "release",
    "eval",
    "check-sources",
)
EXIT_BUSY = 75  # as memrun: nothing ran, retry later


@contextmanager
def quiet_pypdf() -> Iterator[None]:
    """pypdf warns on stderr; the CLI must print only JSON there."""
    logger = logging.getLogger("pypdf")
    old = logger.level
    logger.setLevel(logging.CRITICAL)
    try:
        yield
    finally:
        logger.setLevel(old)


def _fetch(url: str, snapshot_dir: Path | None) -> int:
    from .fetch import FetchError, fetch_page
    from .registry import public_final_url

    try:
        with quiet_pypdf():
            page = fetch_page(url, snapshot_dir=snapshot_dir)
    except FetchError as exc:
        print(json.dumps({"error": exc.kind, "url": exc.url}), file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "url": page.url,
                "final_url": public_final_url(page.url, page.final_url),
                "content_type": page.content_type,
                "method": page.method,
                "sha256": page.sha256,
                "fetched_at": page.fetched_at,
                "snapshot_path": str(page.snapshot_path),
                "chars": len(page.text),
                "linked_pdfs": page.linked_pdfs,
            }
        )
    )
    return 0


def _iso_date(text: str) -> date:
    value = date.fromisoformat(text)
    if value.isoformat() != text:  # also accepts 20260401 and week dates
        raise ValueError("not YYYY-MM-DD")
    return value


def _build(
    input_dir: Path, output_dir: Path, release_date: date, previous_dir: Path | None
) -> int:
    from .build import BuildError, build

    try:
        summary = build(input_dir, output_dir, release_date, previous_dir)
    except BuildError as exc:
        print(json.dumps(exc.as_dict()), file=sys.stderr)
        return 1
    print(json.dumps(summary))
    return 0


def _fail(error: str, code: int = 1, **details: Any) -> int:
    print(json.dumps({"error": error, **details}), file=sys.stderr)
    return code


def _load_states(states: list[str]) -> tuple[dict[str, "Entry"], list[str]] | None:
    """The registry and the wanted states, or None after printing the error."""
    from .config import ConfigError
    from .registry import load_registry

    try:
        registry = load_registry()
    except ConfigError as exc:
        _fail("registry", problems=exc.problems)
        return None
    wanted = list(dict.fromkeys(state.upper() for state in states)) or list(registry)
    if unknown := [state for state in wanted if state not in registry]:
        _fail("unknown_state", states=unknown)
        return None
    return registry, wanted


def _check_sources(states: list[str]) -> int:
    from .registry import check_sources

    if (loaded := _load_states(states)) is None:
        return 1
    registry, wanted = loaded
    failed = False
    with quiet_pypdf():
        for row in check_sources(registry[state] for state in wanted):
            print(json.dumps(row), flush=True)
            failed |= row["result"] != "ok"
    return int(failed)


def _fetch_all(store_dir: Path, run_date: date, states: list[str]) -> int:
    from .fetch_all import Store, StoreError, fetch_all, summarize
    from .locks import HighLockBusy, StateDirError, high_lock

    if (loaded := _load_states(states)) is None:
        return 1
    registry, wanted = loaded
    records = []
    try:
        with high_lock(), quiet_pypdf():
            for record in fetch_all(registry, wanted, Store(store_dir), run_date):
                print(json.dumps(asdict(record)), flush=True)
                records.append(record)
    except HighLockBusy:
        return _fail("busy", EXIT_BUSY)
    except StateDirError as exc:
        return _fail("lock", problem=str(exc))
    except StoreError as exc:
        return _fail("store", problem=str(exc))
    print(json.dumps(summarize(registry, wanted, records)))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cmprp")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in COMMANDS:
        p = sub.add_parser(name, help=f"{name} stage")
        if name == "fetch":
            p.add_argument("url")
            p.add_argument("--snapshot-dir", type=Path, default=None)
        elif name == "eval":
            p.add_argument("--predictions", type=Path, required=True)
            p.add_argument("--report", type=Path, default=None)
            p.add_argument("--fixtures", type=Path, default=None)
            p.add_argument("--write-baseline", action="store_true")
        elif name == "build":
            p.add_argument("--input", type=Path, required=True)
            p.add_argument("--output", type=Path, required=True)
            p.add_argument(
                "--release-date",
                type=_iso_date,
                required=True,
                metavar="YYYY-MM-DD",
            )
            last = p.add_mutually_exclusive_group(required=True)
            last.add_argument(
                "--previous",
                type=Path,
                metavar="DIR",
                help="the last release's Parquet files, to keep its IDs",
            )
            last.add_argument(
                "--first-release",
                action="store_true",
                help="there is no last release: every ID is new",
            )
        elif name == "fetch-all":
            p.add_argument("--store", type=Path, required=True)
            p.add_argument("--run-date", type=_iso_date, required=True)
            p.add_argument("states", nargs="*", metavar="ST")
        elif name == "check-sources":
            p.add_argument("states", nargs="*", metavar="ST")
    args = parser.parse_args(argv)
    if args.command == "fetch":
        return _fetch(args.url, args.snapshot_dir)
    if args.command == "fetch-all":
        return _fetch_all(args.store, args.run_date, args.states)
    if args.command == "build":
        return _build(args.input, args.output, args.release_date, args.previous)
    if args.command == "eval":
        from .eval import DEFAULT_FIXTURES, run_eval

        return run_eval(
            args.predictions,
            args.fixtures or DEFAULT_FIXTURES,
            args.report,
            args.write_baseline,
        )
    if args.command == "check-sources":
        return _check_sources(args.states)
    print(f"{args.command}: not implemented", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
