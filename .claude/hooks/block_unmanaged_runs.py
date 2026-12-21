#!/usr/bin/env python3
"""PreToolUse hook: block agent and pipeline runs not started through memrun."""

import json
import re
import sys

SEGMENT_SPLIT = re.compile(r"&&|\|\||;|\|")
BLOCKED = re.compile(
    r"^(?:uv\s+run\s+)?(?:codex\s+exec|claude\s+-p|cmprp\s+(?:fetch|extract))\b"
)
MESSAGE = "Blocked: start this through `memrun --no-wait --key K -- CMD` (ADR-012)."


def blocked(command: str) -> bool:
    for segment in SEGMENT_SPLIT.split(command):
        segment = segment.strip()
        if segment.startswith("memrun"):
            continue
        if BLOCKED.match(segment) or re.search(r"\b(codex exec|claude -p)\b", segment):
            return True
    return False


def main() -> int:
    try:
        command = json.load(sys.stdin)["tool_input"]["command"]
        if not isinstance(command, str):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        print("Blocked: unreadable hook input (fails closed).", file=sys.stderr)
        return 2
    if blocked(command):
        print(MESSAGE, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
