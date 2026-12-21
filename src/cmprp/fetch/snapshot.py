"""Write fetched pages to disk and promote a snapshot to a test fixture."""

import hashlib
import json
import shutil
from pathlib import Path

DEFAULT_SNAPSHOT_DIR = Path(".cache/cmprp/snapshots")
FIXTURES_DIR = Path(__file__).resolve().parents[3] / "tests" / "fixtures"


def snapshot_folder(root: Path, url: str, fetched_at: str) -> Path:
    return root / hashlib.sha256(url.encode("utf-8")).hexdigest() / fetched_at


def write_snapshot(
    folder: Path, raw: bytes, raw_name: str, text: str, meta: dict
) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / raw_name).write_bytes(raw)
    (folder / "text.txt").write_text(text, encoding="utf-8")
    (folder / "meta.json").write_text(
        json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def copy_snapshot_to_fixture(
    snapshot: Path, name: str, *, fixtures_dir: Path = FIXTURES_DIR
) -> Path:
    """Copy raw page, text.txt and meta.json to <fixtures_dir>/<name>/. Never overwrites."""
    if not name or Path(name).name != name or name in (".", ".."):
        raise ValueError(f"bad fixture name: {name!r}")
    dest = fixtures_dir / name
    if dest.exists():
        raise FileExistsError(dest)
    dest.mkdir(parents=True)
    for file in ("page.html", "page.pdf", "text.txt", "meta.json"):
        if (snapshot / file).exists():
            shutil.copy2(snapshot / file, dest / file)
    return dest
