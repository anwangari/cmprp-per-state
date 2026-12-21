"""`memrun [--wait|--no-wait] --key K [--issue N --role R --provider P] -- CMD...`"""

from __future__ import annotations

import argparse
import signal
import sys
from pathlib import Path

from cmprp.locks import StateDirError

from .config import DEFAULT_PATH, ConfigError, load_config
from .runner import Deps, Job, default_deps, run


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="memrun",
        usage="memrun [--wait|--no-wait] --key K [--issue N --role R --provider P] -- CMD...",
        description="Run CMD under memory admission and guard (ADR-012).",
    )
    p.add_argument("--wait", action="store_true", help="block until admitted")
    p.add_argument(
        "--no-wait", action="store_true", help="exit 75 if not admitted (default)"
    )
    p.add_argument("--key", required=True, help="pipeline step, e.g. extract")
    p.add_argument("--issue", type=int)
    p.add_argument("--role")
    p.add_argument("--provider")
    return p


def parse(argv: list[str]) -> Job:
    parser = _parser()
    split = argv.index("--") if "--" in argv else len(argv)
    args = parser.parse_args(argv[:split])
    cmd = argv[split + 1 :]
    if not cmd:
        parser.error("missing CMD after '--'")
    if args.wait and args.no_wait:
        parser.error("--wait and --no-wait are exclusive")
    return Job(args.key, args.issue, args.role, args.provider, cmd, args.wait)


def install_signal_handlers() -> None:
    """SIGTERM and SIGHUP unwind like Ctrl-C, so the active file is removed."""
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, lambda n, _frame: sys.exit(128 + n))


def main(
    argv: list[str] | None = None,
    deps: Deps | None = None,
    config_path: Path = DEFAULT_PATH,
) -> int:
    job = parse(sys.argv[1:] if argv is None else argv)
    if deps is None:
        install_signal_handlers()
        try:
            deps = default_deps(load_config(config_path))
        except (ConfigError, StateDirError) as err:
            print(err, file=sys.stderr)
            return 1
    return run(job, deps)


if __name__ == "__main__":
    sys.exit(main())
