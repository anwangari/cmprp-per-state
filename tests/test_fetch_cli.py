import json
import subprocess
import sys
from pathlib import Path

from conftest import FIXTURES, FixtureServer

KEYS = {
    "url",
    "final_url",
    "content_type",
    "method",
    "sha256",
    "fetched_at",
    "snapshot_path",
    "chars",
    "linked_pdfs",
}


def run(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    exe = Path(sys.executable).parent / "cmprp"
    return subprocess.run(
        [str(exe), "fetch", *args],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        check=False,
    )


def test_cli_prints_json(server: FixtureServer, tmp_path: Path) -> None:
    server.file("/basic", "basic.html", "text/html; charset=utf-8")
    result = run(tmp_path, server.url("/basic"))
    assert result.returncode == 0
    out = json.loads(result.stdout)
    assert set(out) == KEYS
    assert out["method"] == "http" and out["url"] == out["final_url"]
    assert out["chars"] > 200
    assert out["linked_pdfs"][0].endswith("/docs/a.pdf")
    assert (Path(out["snapshot_path"]) / "text.txt").exists() or (
        tmp_path / out["snapshot_path"] / "text.txt"
    ).exists()
    assert result.stdout.count("\n") == 1


def test_cli_error_json_and_exit_1(server: FixtureServer, tmp_path: Path) -> None:
    result = run(tmp_path, server.url("/missing"))
    assert result.returncode == 1
    assert result.stdout == ""
    assert json.loads(result.stderr) == {
        "error": "http_404",
        "url": server.url("/missing"),
    }


def test_help_still_lists_fetch(tmp_path: Path) -> None:
    exe = Path(sys.executable).parent / "cmprp"
    out = subprocess.run(
        [str(exe), "--help"], capture_output=True, text=True, check=False
    )
    assert "fetch" in out.stdout


def test_fixtures_exist() -> None:
    assert (FIXTURES / "basic.html").exists()
