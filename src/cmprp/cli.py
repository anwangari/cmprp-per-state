"""Command line entry point."""

import argparse
import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

# Library log lines stay off stderr: on failure it must hold one JSON object.
logging.getLogger("cmprp").addHandler(logging.NullHandler())

COMMANDS = ("fetch", "extract", "build", "gate", "release", "eval", "check-sources")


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


def _build(input_dir: Path, output_dir: Path) -> int:
    from .build import BuildError, build

    try:
        summary = build(input_dir, output_dir)
    except BuildError as exc:
        print(json.dumps(exc.as_dict()), file=sys.stderr)
        return 1
    print(json.dumps(summary))
    return 0


def _check_sources(states: list[str]) -> int:
    from .config import ConfigError
    from .registry import check_sources, load_registry

    try:
        registry = load_registry()
    except ConfigError as exc:
        print(
            json.dumps({"error": "registry", "problems": exc.problems}), file=sys.stderr
        )
        return 1
    wanted = [state.upper() for state in states] or list(registry)
    if unknown := [state for state in wanted if state not in registry]:
        print(
            json.dumps({"error": "unknown_state", "states": unknown}), file=sys.stderr
        )
        return 1
    failed = False
    with quiet_pypdf():
        for row in check_sources(registry[state] for state in dict.fromkeys(wanted)):
            print(json.dumps(row), flush=True)
            failed |= row["result"] != "ok"
    return int(failed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cmprp")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in COMMANDS:
        p = sub.add_parser(name, help=f"{name} stage")
        if name == "fetch":
            p.add_argument("url")
            p.add_argument("--snapshot-dir", type=Path, default=None)
        elif name == "build":
            p.add_argument("--input", type=Path, required=True)
            p.add_argument("--output", type=Path, required=True)
        elif name == "check-sources":
            p.add_argument("states", nargs="*", metavar="ST")
    args = parser.parse_args(argv)
    if args.command == "fetch":
        return _fetch(args.url, args.snapshot_dir)
    if args.command == "build":
        return _build(args.input, args.output)
    if args.command == "check-sources":
        return _check_sources(args.states)
    print(f"{args.command}: not implemented", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
