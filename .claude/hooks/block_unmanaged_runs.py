#!/usr/bin/env python3
"""PreToolUse hook: block agent and pipeline runs not started through memrun."""

import json
import re
import shlex
import sys

PIPELINE = re.compile(
    r"^(?:\w+=\S*\s+)*(?:\{\s+)?(?:uv\s+run\s+)?cmprp\s+(?:fetch|extract)\b"
)
AGENT = re.compile(r"\b(?:codex\s+exec|claude\s+-p)\b")
MESSAGE = "Blocked: start this through `memrun --no-wait --key K -- CMD` (ADR-012)."


class Unparsable(Exception):
    pass


def _closing(text: str, start: int, opener: str) -> int:
    """Index of the character that closes a substitution opened before `start`."""
    depth = 1
    i = start
    while i < len(text):
        c = text[i]
        if c == "\\" and opener == "`":
            i += 1
        elif opener == "`" and c == "`":
            return i
        elif opener == "(":
            depth += (c == "(") - (c == ")")
            if depth == 0:
                return i
        i += 1
    raise Unparsable("unterminated substitution")


def split_segments(command: str) -> tuple[list[str], list[str]]:
    """Segments split on unquoted operators; bodies of substitutions outside '...'."""
    segments, bodies, cur = [], [], []
    quote, i, at_word_start = "", 0, True
    while i < len(command):
        c = command[i]
        word_start, at_word_start = at_word_start, False
        if quote == "'":
            quote = "" if c == "'" else quote
        elif c == "\\" and command.startswith("\\\n", i):
            at_word_start = word_start
            i += 2
            continue
        elif c == "\\":
            cur.append(command[i : i + 2])
            i += 2
            continue
        elif c == "$" and command.startswith("$(", i) or c == "`":
            opener = "(" if c == "$" else "`"
            begin = i + (2 if c == "$" else 1)
            end = _closing(command, begin, opener)
            bodies.append(command[begin:end])
            cur.append("X")
            i = end + 1
            continue
        elif quote == '"':
            quote = "" if c == '"' else quote
        elif c in "'\"":
            quote = c
        elif c == "#" and word_start:
            end = command.find("\n", i)
            i = len(command) if end < 0 else end
            continue
        elif c in "\n;&|()":
            segments.append("".join(cur))
            cur, at_word_start = [], True
            i += 1
            continue
        elif c in " \t":
            at_word_start = True
        cur.append(c)
        i += 1
    if quote:
        raise Unparsable("unterminated quote")
    segments.append("".join(cur))
    return segments, bodies


def blocked(command: str) -> bool:
    try:
        segments, bodies = split_segments(command)
        if any(blocked(body) for body in bodies):
            return True
        for segment in segments:
            tokens = shlex.split(segment)
            if not tokens:
                continue
            if tokens[0] == "memrun" and "--" in tokens[1:-1]:
                continue
            text = " ".join(tokens)
            if PIPELINE.match(text) or AGENT.search(text):
                return True
    except (Unparsable, ValueError):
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
