import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / ".claude" / "hooks" / "block_unmanaged_runs.py"


def call(stdin: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(HOOK)],
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


def bash(command: str) -> subprocess.CompletedProcess[str]:
    return call(json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}))


@pytest.mark.parametrize(
    "command",
    [
        "codex exec -C ../x -s read-only -",
        'claude -p "hi"',
        "uv run cmprp fetch",
        "cd x && cmprp extract",
        "ls | codex exec -",
        "true; claude -p x",
        "false || uv run cmprp extract --state OH",
        'echo "claude -p"',
        "memrun --key k -- true\ncodex exec -",
        "memrun --key k -- true & claude -p x",
        "memrun --key k -- true $(claude -p x)",
        "memrun --key k -- true `claude -p x`",
        "memrun --key k -- true; (claude -p x)",
        "memrun claude -p x",
        "echo ok &\nuv run cmprp fetch",
        "FOO=1 cmprp extract",
        'echo "memrun --key k -- x; claude -p y"',
        "echo 'x'; claude -p y",
        'memrun --key k -- echo "$(claude -p x)"',
        "memrun --key k -- echo `codex exec -`",
        "memrun --key k -- true; echo 'unterminated",
        "memrun --key k -- true # it's fine\nclaude -p x",
        "memrun --key k -- true # it's\nclaude -p x # it's",
        'memrun --key k -- true # "a\ncodex exec - # b"',
        'memrun --key k -- true # say "hi\ncodex exec -',
        "memrun --key k -- true #'\nuv run cmprp fetch",
        "echo a#b'; claude -p x",
        "memrun --key k -- echo a\\ #; claude -p x",
        "memrun --key k -- echo a''#; claude -p x",
        'memrun --key k -- echo ""#; claude -p x',
        "memrun --key k -- echo $x#; claude -p x",
    ],
)
def test_blocked(command: str) -> None:
    r = bash(command)
    assert r.returncode == 2
    assert "memrun" in r.stderr


@pytest.mark.parametrize(
    "command",
    [
        "memrun --no-wait --key extract -- uv run cmprp extract",
        "uv run pytest -q",
        "memrun --key x -- codex exec -s read-only -",
        "uv run cmprp build",
        "git status && uv run ruff check .",
        'memrun --key k -- claude -p "line one\nline two; x & y | z"',
        "memrun --key k -- claude -p 'a\nb && c'",
        "memrun --key k -- echo '$(date)'",
        'memrun --key k -- echo "$(date)"',
        "uv run pytest -q # don't run claude -p here",
        "memrun --key k -- echo a#b",
        "uv run pytest -q \\\n# don't run claude -p here",
        "memrun --key k -- echo x;# claude -p x",
        "memrun --key k -- echo x\t# claude -p x",
        "memrun --key k -- echo '# not a comment'; uv run pytest",
    ],
)
def test_allowed(command: str) -> None:
    assert bash(command).returncode == 0


@pytest.mark.parametrize(
    "stdin",
    ["", "not json", "[]", '{"tool_input": {}}', '{"tool_input": {"command": 5}}'],
)
def test_malformed_fails_closed(stdin: str) -> None:
    assert call(stdin).returncode == 2


def test_settings_wires_only_the_hook() -> None:
    cfg = json.loads((ROOT / ".claude" / "settings.json").read_text())
    assert cfg == {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [
                        {
                            "type": "command",
                            "command": '"$CLAUDE_PROJECT_DIR"/.claude/hooks/block_unmanaged_runs.py',
                        }
                    ],
                }
            ]
        }
    }
    assert HOOK.stat().st_mode & 0o111
