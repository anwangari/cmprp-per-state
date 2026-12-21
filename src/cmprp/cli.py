"""Command line entry point."""

import argparse
import sys

COMMANDS = ("fetch", "extract", "build", "gate", "release", "eval")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cmprp")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in COMMANDS:
        sub.add_parser(name, help=f"{name} stage")
    args = parser.parse_args(argv)
    print(f"{args.command}: not implemented", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
