"""Write fetched pages to disk and promote a snapshot to a test fixture."""

import hashlib
import json
import shutil
from pathlib import Path

DEFAULT_SNAPSHOT_DIR = Path(".cache/cmprp/snapshots")
FIXTURES_DIR = Path(__file__).resolve().parents[3] / "tests" / "fixtures"
SNAPSHOT_FILES = ("page.html", "rendered.html", "page.pdf", "text.txt", "meta.json")


def new_snapshot_folder(root: Path, url: str, fetched_at: str, raw: bytes) -> Path:
    """Create <root>/<sha256 of url>/<fetched_at>-<8 hex of body hash>[-n]; never reuse one."""
    parent = root / hashlib.sha256(url.encode("utf-8")).hexdigest()
    stem = f"{fetched_at}-{hashlib.sha256(raw).hexdigest()[:8]}"
    parent.mkdir(parents=True, exist_ok=True)
    for n in range(1000):
        folder = parent / (stem if n == 0 else f"{stem}-{n}")
        try:
            folder.mkdir()
        except FileExistsError:
            continue
        return folder
    raise FileExistsError(parent / stem)


def write_snapshot(folder: Path, files: dict[str, bytes], meta: dict) -> None:
    for name, data in files.items():
        (folder / name).write_bytes(data)
    (folder / "meta.json").write_text(
        json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def fixture_html(folder: Path) -> bytes:
    """HTML to replay in a test: the rendered DOM when the page needed a browser."""
    rendered = folder / "rendered.html"
    return (rendered if rendered.exists() else folder / "page.html").read_bytes()


def copy_snapshot_to_fixture(
    snapshot: Path, name: str, *, fixtures_dir: Path = FIXTURES_DIR
) -> Path:
    """Copy the snapshot files to <fixtures_dir>/<name>/. Never overwrites."""
    if not name or Path(name).name != name or name in (".", ".."):
        raise ValueError(f"bad fixture name: {name!r}")
    dest = fixtures_dir / name
    if dest.exists():
        raise FileExistsError(dest)
    dest.mkdir(parents=True)
    for file in SNAPSHOT_FILES:
        if (snapshot / file).exists():
            shutil.copy2(snapshot / file, dest / file)
    return dest
