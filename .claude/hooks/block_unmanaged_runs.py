#!/usr/bin/env python3
"""PreToolUse hook: block agent and pipeline runs not started through memrun."""

import json
import re
import sys

BOUNDARY = re.compile(r"\$\(|[\n;&|`()]")
MANAGED = re.compile(r"^memrun\s+(?:\S+\s+)*?--\s+\S")
PIPELINE = re.compile(r"^(?:\w+=\S*\s+)*(?:uv\s+run\s+)?cmprp\s+(?:fetch|extract)\b")
AGENT = re.compile(r"\b(?:codex\s+exec|claude\s+-p)\b")
MESSAGE = "Blocked: start this through `memrun --no-wait --key K -- CMD` (ADR-012)."


def blocked(command: str) -> bool:
    for segment in BOUNDARY.split(command):
        segment = segment.strip()
        if MANAGED.match(segment):
            continue
        if PIPELINE.match(segment) or AGENT.search(segment):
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
