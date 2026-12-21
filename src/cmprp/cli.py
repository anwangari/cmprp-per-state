"""Command line entry point."""

import argparse
import json
import logging
import sys
from pathlib import Path

# Library log lines stay off stderr: on failure it must hold one JSON object.
logging.getLogger("cmprp").addHandler(logging.NullHandler())

COMMANDS = ("fetch", "extract", "build", "gate", "release", "eval")


def _fetch(url: str, snapshot_dir: Path | None) -> int:
    from .fetch import FetchError, fetch_page

    try:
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cmprp")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in COMMANDS:
        p = sub.add_parser(name, help=f"{name} stage")
        if name == "fetch":
            p.add_argument("url")
            p.add_argument("--snapshot-dir", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.command == "fetch":
        return _fetch(args.url, args.snapshot_dir)
    print(f"{args.command}: not implemented", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
