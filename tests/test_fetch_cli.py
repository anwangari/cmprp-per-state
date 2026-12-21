import json
import subprocess
import sys
from pathlib import Path

from conftest import FIXTURES, FixtureServer, Route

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


def run(
    tmp_path: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    exe = Path(sys.executable).parent / "cmprp"
    return subprocess.run(
        [str(exe), "fetch", *args],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        check=False,
        env=env,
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


def test_cli_snapshot_write_error(server: FixtureServer, tmp_path: Path) -> None:
    server.file("/basic", "basic.html", "text/html; charset=utf-8")
    blocker = tmp_path / "file"
    blocker.write_text("x")
    result = run(tmp_path, server.url("/basic"), "--snapshot-dir", str(blocker))
    assert result.returncode == 1
    assert json.loads(result.stderr)["error"] == "snapshot_write"


def test_cli_stderr_is_one_json_when_render_unavailable(
    server: FixtureServer, tmp_path: Path
) -> None:
    import os

    server.file("/thin", "thin.html", "text/html; charset=utf-8")
    env = {**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(tmp_path / "none")}
    result = run(tmp_path, server.url("/thin"), env=env)
    assert result.returncode == 1
    assert result.stderr.count("\n") == 1
    assert json.loads(result.stderr) == {"error": "empty", "url": server.url("/thin")}


def test_cli_truncated_pdf_stderr_is_one_json(
    server: FixtureServer, tmp_path: Path
) -> None:
    pdf = (FIXTURES / "sample.pdf").read_bytes()
    server.routes["/t.pdf"] = Route(
        pdf[: len(pdf) // 2], headers={"Content-Type": "application/pdf"}
    )
    result = run(tmp_path, server.url("/t.pdf"))
    assert result.returncode == 1
    assert result.stderr.count("\n") == 1
    assert json.loads(result.stderr)["error"] in ("pdf_parse", "empty")


def test_quiet_pypdf_restores_level() -> None:
    import logging

    from cmprp.cli import quiet_pypdf

    logger = logging.getLogger("pypdf")
    old = logger.level
    logger.setLevel(logging.WARNING)
    try:
        with quiet_pypdf():
            assert logger.level == logging.CRITICAL
        assert logger.level == logging.WARNING
    finally:
        logger.setLevel(old)
