import json
import subprocess
import sys
from pathlib import Path

from memrun import tracker
from memrun.admission import admit
from memrun.state import State
from memrun_fakes import CFG, GIB, MIB

from cmprp.locks import try_lock

FIELDS = [
    "run_id",
    "key",
    "issue",
    "role",
    "provider",
    "cmd",
    "started",
    "ended",
    "peak_mb",
    "exit",
    "class",
    "status",
    "killed",
]


def rec(key: str, status: str, peak: int = 100, cls: str = "normal") -> dict:
    return tracker.make_record(
        run_id="x",
        key=key,
        issue=None,
        role=None,
        provider=None,
        cmd="true",
        started="2026-01-01T00:00:00+00:00",
        ended="2026-01-01T00:00:01+00:00",
        peak_mb=peak,
        exit_code=0,
        cls=cls,
        status=status,
        killed=status == "killed",
    )


def test_record_has_exactly_the_fields() -> None:
    assert list(rec("k", "done")) == FIELDS


def test_classify_branches() -> None:
    lim = 6144
    assert tracker.classify([], "k", lim) == "normal"
    assert tracker.classify([rec("k", "done", 6144)], "k", lim) == "normal"
    assert tracker.classify([rec("k", "done", 6145)], "k", lim) == "high"
    assert tracker.classify([rec("k", "guard")], "k", lim) == "high"
    assert tracker.classify([rec("k", "killed")], "k", lim) == "high"
    assert (
        tracker.classify([rec("k", "done", 9000), rec("k", "done", 10)], "k", lim)
        == "normal"
    )
    assert (
        tracker.classify([rec("k", "guard"), rec("k", "done", 10)], "k", lim)
        == "normal"
    )
    assert (
        tracker.classify([rec("k", "done", 9000), rec("k", "not_started")], "k", lim)
        == "high"
    )
    assert tracker.classify([rec("other", "guard")], "k", lim) == "normal"


def test_last_done_peak() -> None:
    rows = [rec("k", "done", 5), rec("k", "guard", 99), rec("k", "done", 7)]
    assert tracker.last_done_peak(rows, "k") == 7
    assert tracker.last_done_peak(rows, "z") is None


def test_concurrent_appends_all_parse(tmp_path: Path) -> None:
    path = tmp_path / "runs.jsonl"
    code = (
        "import sys;from pathlib import Path;from memrun import tracker\n"
        f"r=dict.fromkeys({FIELDS!r});r['cmd']='x'*3000\n"
        "for i in range(100): tracker.append(Path(sys.argv[1]), r)\n"
    )
    procs = [
        subprocess.Popen([sys.executable, "-c", code, str(path)]) for _ in range(2)
    ]
    assert all(p.wait() == 0 for p in procs)
    lines = path.read_text().splitlines()
    assert len(lines) == 200
    assert all(json.loads(line)["cmd"] == "x" * 3000 for line in lines)


def test_normal_admission_boundary(tmp_path: Path) -> None:
    st = State(tmp_path)
    assert not admit(st, CFG, 2 * GIB - MIB, "k").admitted
    d = admit(st, CFG, 2 * GIB, "k")
    assert d.admitted and d.cls == "normal" and d.lock_fd is None


def test_high_needs_expected_peak_plus_two_gb(tmp_path: Path) -> None:
    st = State(tmp_path)
    st.append(rec("k", "done", 8192))
    need = 8192 * MIB + 2 * GIB
    assert not admit(st, CFG, need - MIB, "k").admitted
    d = admit(st, CFG, need, "k")
    assert d.admitted and d.cls == "high" and d.lock_fd is not None


def test_high_without_done_peak_uses_high_peak_gb(tmp_path: Path) -> None:
    st = State(tmp_path)
    st.append(rec("k", "guard"))
    need = 6 * GIB + 2 * GIB
    assert not admit(st, CFG, need - MIB, "k").admitted
    assert admit(st, CFG, need, "k").admitted


def test_high_denied_when_lock_held_elsewhere(tmp_path: Path) -> None:
    st = State(tmp_path)
    st.append(rec("k", "guard"))
    other = try_lock(st.high_lock)
    d = admit(st, CFG, 64 * GIB, "k")
    assert not d.admitted
    assert other is not None


def test_paused_denies_everything(tmp_path: Path) -> None:
    st = State(tmp_path)
    st.pause()
    assert not admit(st, CFG, 64 * GIB, "k").admitted
    st.paused.unlink()
    assert admit(st, CFG, 64 * GIB, "k").admitted
