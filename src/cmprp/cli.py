"""Command line entry point."""

import argparse
import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path

# Library log lines stay off stderr: on failure it must hold one JSON object.
logging.getLogger("cmprp").addHandler(logging.NullHandler())

COMMANDS = ("fetch", "extract", "build", "gate", "release", "eval")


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
                "final_url": page.final_url,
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
    args = parser.parse_args(argv)
    if args.command == "fetch":
        return _fetch(args.url, args.snapshot_dir)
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
    print(f"{args.command}: not implemented", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
