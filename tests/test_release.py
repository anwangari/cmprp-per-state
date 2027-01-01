"""Release stage: what is published, and that the old folder survives every failure.

Every page, name and address is invented.
"""

import csv
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable
from datetime import date
from hashlib import sha256
from pathlib import Path

import duckdb
import pytest
from frictionless import Package, Resource, system
from test_gate import SECRET, WEEK2, World, made, open_world  # noqa: F401 - fixtures

from cmprp import cli, gate, release
from cmprp.build import build
from cmprp.release import BUILT_FILES, MANIFEST, PACKAGE, RELEASE_FILES
from cmprp.schema import KEYS, load_columns

ALL_FILES = {*BUILT_FILES, *RELEASE_FILES}
DICTIONARY = Path(__file__).parents[1] / "docs" / "DATA_DICTIONARY.md"
STATUS = "SELECT opportunity_id, review_status FROM read_parquet(?)"


@pytest.fixture
def second(open_world) -> World:  # noqa: F811
    world = open_world("second")
    world.output = world.root / "data" / "latest"
    world.output.parent.mkdir()
    return world


@pytest.fixture
def replacing(second) -> World:
    """The published folder holds the last release."""
    shutil.copytree(second.previous, second.output)
    return second


@pytest.fixture(scope="module")
def published_root(made, tmp_path_factory) -> Path:  # noqa: F811
    root = tmp_path_factory.mktemp("published") / "second"
    shutil.copytree(made["second"], root)
    world = World(root)
    world.day, world.output = WEEK2, root / "data" / "latest"
    world.output.parent.mkdir()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(gate, "DEFAULT_FIXTURES", world.fixtures)
        assert run(world) == 0
        shutil.rmtree(world.release)
        shutil.copytree(world.output, world.release)
        assert world.judge()["problems"] == []
    return root


@pytest.fixture
def published(published_root, tmp_path, monkeypatch) -> World:
    """The published folder, which is also the one that the gate reads."""
    root = tmp_path / "second"
    shutil.copytree(published_root, root)
    world = World(root)
    world.day, world.output = WEEK2, root / "data" / "latest"
    monkeypatch.setattr(gate, "DEFAULT_FIXTURES", world.fixtures)
    return world


def run(world: World, output: Path | None = None) -> int:
    args = ["release", *world.args()[1:], "--output", str(output or world.output)]
    return cli.main(args)


def contents(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in folder.iterdir()} if folder.exists() else {}


def beside(world: World) -> set[str]:
    return {path.name for path in world.output.parent.iterdir()}


def statuses(folder: Path) -> dict[str, str | None]:
    path = str(folder / "opportunities.parquet")
    return dict(duckdb.execute(STATUS, [path]).fetchall())


def manifest(world: World) -> dict:
    return json.loads((world.output / MANIFEST).read_text(encoding="utf-8"))


# A good release


def test_good_release_is_published(replacing, capsys):
    before = contents(replacing.release)
    assert run(replacing) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["published"], result["passed"]) == (True, True)
    assert beside(replacing) == {"latest"}
    after = contents(replacing.output)
    assert after.keys() == ALL_FILES
    changed = {name for name in before if before[name] != after[name]}
    assert changed == {"opportunities.csv", "opportunities.parquet"}
    assert contents(replacing.release) == before


def test_first_publication_and_a_folder_with_only_gitkeep(second):
    second.output.mkdir()
    (second.output / ".gitkeep").touch()
    assert run(second) == 0
    assert contents(second.output).keys() == ALL_FILES


def test_only_an_empty_review_status_becomes_auto_passed(second):
    second.edit(
        "UPDATE opportunities SET review_status = NULL",
        "UPDATE opportunities SET review_status = 'flagged' WHERE state_abb = 'KY' "
        "AND title LIKE 'Staff%'",
        "UPDATE opportunities SET review_status = 'human_verified' "
        "WHERE state_abb = 'KY' AND title NOT LIKE 'Staff%'",
    )
    before = statuses(second.release)
    assert {*before.values()} == {None, "flagged", "human_verified"}
    assert run(second) == 0
    wanted = {key: value or "auto_passed" for key, value in before.items()}
    assert statuses(second.output) == wanted
    with (second.output / "opportunities.csv").open(newline="") as file:
        rows = {r["opportunity_id"]: r["review_status"] for r in csv.DictReader(file)}
    assert rows == wanted


def test_gate_and_build_accept_the_published_folder_as_previous(second):
    """The same pages a week later: only what the week changed, no `review_status`."""
    assert run(second) == 0
    for folder in (second.previous, second.old_input, second.release):
        shutil.rmtree(folder)
    shutil.copytree(second.output, second.previous)
    shutil.copytree(second.input, second.old_input)
    build(second.input, second.release, date.fromisoformat(WEEK2), second.previous)
    assert second.judge()["problems"] == []
    assert (second.release / "changes.csv").read_text().count("\n") == 1
    assert statuses(second.release) == statuses(second.output)
    assert run(second) == 0


def test_changes_do_not_list_the_review_status(replacing):
    """`auto_passed` in the last release, `flagged` or empty in this one."""
    replacing.change_previous("UPDATE opportunities SET review_status = 'auto_passed'")
    assert run(replacing) == 0
    text = (replacing.output / "changes.csv").read_text()
    assert "title,Resident Comfort Grant" in text
    assert "review_status" not in text


def test_same_input_gives_the_same_bytes(second):
    other = second.root / "elsewhere" / "copy"
    other.parent.mkdir()
    assert run(second) == run(second, other) == 0
    assert contents(second.output) == contents(other)
    assert run(second) == 0  # over itself
    assert contents(second.output) == contents(other)


def test_nothing_of_the_machine_is_published(second, monkeypatch):
    canary = "zq7canary"
    for name in ("LLM_API_KEY", "GEMINI_API_KEY", "USER", "LOGNAME", "HOSTNAME"):
        monkeypatch.setenv(name, canary)
    monkeypatch.setattr("socket.gethostname", lambda: canary)
    assert run(second) == 0
    for name, data in contents(second.output).items():
        for private in (canary, str(second.root), second.root.name + "/", SECRET):
            assert private.encode() not in data, name


# The manifest


def test_manifest_matches_the_files_and_tables(second):
    second.edit_json(
        second.input / "TN.json",  # kept its data: an older model and prompt
        lambda r: (
            r["pages"][0].update(extracted_by="example/older"),
            r["extracted_from"].update(setting="1" * 64),
        ),
    )
    second.edit_json(
        second.input / "US.json",
        lambda r: r["pages"][0].update(extracted_by="example/federal"),
    )
    assert run(second) == 0
    found, files = manifest(second), contents(second.output)
    assert found["files"] == {
        name: {"sha256": sha256(data).hexdigest(), "bytes": len(data)}
        for name, data in sorted(files.items())
        if name != MANIFEST
    }
    for table in KEYS:
        with (second.output / f"{table}.csv").open(newline="") as file:
            assert found["rows"][table] == len(list(csv.reader(file))) - 1 > 0
    assert found["inputs_sha256"] == {
        path.stem: sha256(path.read_bytes()).hexdigest()
        for path in second.input.iterdir()
    }
    report = json.loads(second.report.read_text())
    assert 0 < found["accuracy"] == report["overall"]["score"] < 1
    assert found["models"] == ["example/federal", "example/model-1", "example/older"]
    assert found["settings_sha256"] == ["0" * 64, "1" * 64]
    assert found["failed_states"] == ["TN", "WY"]
    assert (found["release_date"], found["schema_version"]) == (WEEK2, "0.1")


def test_schema_version_is_the_one_of_the_dictionary():
    text = DICTIONARY.read_text(encoding="utf-8")
    assert f"Working draft v{release.SCHEMA_VERSION}. " in text


# The description


def test_datapackage_is_valid_and_the_csv_files_match_it(published):
    with system.use_context(trusted=False):
        package = Package(str(published.output / PACKAGE))
        assert {r.name for r in package.resources} == {
            table + end for table in KEYS for end in ("", "-parquet")
        }
        for name in [r.name for r in package.resources if r.format == "parquet"]:
            package.remove_resource(name)  # it needs pandas; see the next test
        report = package.validate()
    assert report.valid, report.flatten(["type", "message"])
    assert [task.stats["rows"] for task in report.tasks] == [
        manifest(published)["rows"][task.name] for task in report.tasks
    ]


@pytest.mark.parametrize(
    ("table", "old", "new", "error"),
    [
        ("opportunities", "auto_passed", "maybe", "constraint-error"),
        ("opportunities", "nursing_facility", "nursing_facilities", "constraint-error"),
        ("opportunities", "50000.00", "a lot", "type-error"),
        ("states", "Kentucky", "Kentucky,x", "extra-cell"),
    ],
)
def test_description_finds_a_wrong_csv(published, table, old, new, error):
    path = published.output / f"{table}.csv"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    resource: Resource = Package(str(published.output / PACKAGE)).get_resource(table)
    assert error in {row[0] for row in resource.validate().flatten(["type"])}


def test_description_finds_a_broken_link_and_a_repeated_key(published):
    path = published.output / "opportunities.csv"
    header, first, second, *rest = path.read_text(encoding="utf-8").splitlines()
    ids = [first.split(",")[0], second.split(",")[0]]
    second = second.replace(ids[1], ids[0])
    path.write_text("\n".join([header, first, second, *rest]), encoding="utf-8")
    package = Package(str(published.output / PACKAGE))
    for table, error in (("opportunities", "primary-key"), ("evidence", "foreign-key")):
        report = package.get_resource(table).validate()
        assert error in {row[0] for row in report.flatten(["type"])}


def test_description_comes_from_the_dictionary(published):
    """Also for Parquet: name, type, meaning and fixed list of every column."""
    package = json.loads((published.output / PACKAGE).read_text(encoding="utf-8"))
    assert package["licenses"][0]["name"] == "CC-BY-4.0"
    assert package["schema_version"] == "0.1"
    kinds = {"string": "VARCHAR", "date": "DATE", "number": "DECIMAL(14,2)"}
    kinds |= {"integer": "INTEGER", "boolean": "BOOLEAN", "array": "VARCHAR[]"}
    resources = {resource["path"]: resource for resource in package["resources"]}
    for table, columns in load_columns().items():
        in_csv, in_parquet = (
            resources[f"{table}.{suffix}"]["schema"] for suffix in ("csv", "parquet")
        )
        path = str(published.output / f"{table}.parquet")
        stored = duckdb.execute("DESCRIBE FROM read_parquet(?)", [path]).fetchall()
        fields = in_parquet["fields"]
        assert [(f["name"], kinds[f["type"]]) for f in fields] == [
            row[:2] for row in stored
        ]
        for schema in (in_csv, in_parquet):
            for field, (name, column) in zip(
                schema["fields"], columns.items(), strict=True
            ):
                assert (field["name"], field["description"]) == (name, column.meaning)
                rules = field.get("arrayItem", field).get("constraints", {})
                if "pattern" in rules:
                    listed = re.findall(r"\w+", rules["pattern"])
                    assert listed == column.values * 2
                else:
                    assert rules.get("enum") == column.values
    fields = resources["opportunities.csv"]["schema"]["fields"]
    title = next(field for field in fields if field["name"] == "title")
    row = f"| `title` | text | LLM | {title['description']} |"
    assert row in DICTIONARY.read_text(encoding="utf-8")


# The gate and the two files


def change_file(name: str, change: Callable[[dict], object]) -> Callable:
    def apply(world: World) -> None:
        world.edit_json(world.release / name, change)

    return apply


def test_gate_checks_every_part_of_the_manifest(published):
    good = (published.release / MANIFEST).read_bytes()
    for key, value in json.loads(good).items():
        wrong = {**value, "x": 1} if isinstance(value, dict) else [value]
        published.edit_json(
            published.release / MANIFEST, lambda m, k=key, w=wrong: m.update({k: w})
        )
        places = [(p["reason"], p["column"]) for p in published.judge()["problems"]]
        assert ("differs_from_release", key) in places
        (published.release / MANIFEST).write_bytes(good)
    (published.release / MANIFEST).write_bytes(good + b" ")
    published.blocked("schema", "differs_from_release", table=MANIFEST, column=None)


def test_gate_sees_a_changed_file(published):
    """Valid as a table, but no longer the file of the manifest."""
    published.edit("UPDATE opportunities SET review_status = 'human_verified'")
    published.blocked("schema", "differs_from_release", table=MANIFEST, column="files")


def test_gate_sees_another_description(published):
    change_file(PACKAGE, lambda p: p.update(title="Another title"))(published)
    found = [(p["check"], p["reason"]) for p in published.judge()["problems"]]
    assert ("schema", "differs_from_dictionary") in found


@pytest.mark.parametrize("name", RELEASE_FILES)
@pytest.mark.parametrize("text", [f"Contact {SECRET} Quagmire", "502-555-0142"])
def test_gate_reads_both_files_for_personal_details(published, name, text):
    change_file(name, lambda data: data.update(note=[{"by": text}]))(published)
    found = [
        (p["check"], p["reason"], p["table"]) for p in published.judge()["problems"]
    ]
    assert ("people", "person", name) in found


MODELS = [
    ("example/502-555-0142", "person"),
    ("example//home/demo/models/local.gguf", "not_a_model"),
    ("/home/demo/models/local.gguf", "not_a_model"),
    ("example/a/b/c", "not_a_model"),
    ("example/model?api_key=canary", "not_a_model"),
    ("example/../model", "not_a_model"),
    ("nameonly", "not_a_model"),
]


@pytest.mark.parametrize(("model", "reason"), MODELS)
def test_wrong_model_name_is_not_published(replacing, capsys, model, reason):
    """It stands in no table: the state has no grant."""
    before = contents(replacing.output)
    replacing.edit_json(
        replacing.input / "AL.json",
        lambda r: r["pages"][0].update(extracted_by=model),
    )
    assert run(replacing) == 1
    out = capsys.readouterr().out
    found = json.loads(out)["problems"]
    places = [(p["check"], p["reason"], p["state"], p["column"]) for p in found]
    assert places == [("people", reason, "AL", "extracted_by")]
    assert model not in out
    assert contents(replacing.output) == before
    assert beside(replacing) == {"latest"}


@pytest.mark.parametrize(("model", "reason"), MODELS)
def test_gate_reads_the_models_of_the_manifest(published, model, reason):
    change_file(MANIFEST, lambda m: m["models"].append(model))(published)
    problems = published.judge()["problems"]
    found = [(p["reason"], p["table"], p["column"]) for p in problems]
    assert (reason, MANIFEST, "models") in found


def test_model_of_a_vendor_at_another_provider_is_accepted(replacing):
    replacing.edit_json(
        replacing.input / "AL.json",
        lambda r: r["pages"][0].update(extracted_by="example/vendor/model-4.1:free"),
    )
    assert run(replacing) == 0
    assert "example/vendor/model-4.1:free" in manifest(replacing)["models"]


@pytest.mark.parametrize("target", ["missing", "real"])
@pytest.mark.parametrize("names", [RELEASE_FILES, ["states.csv"], ["states.parquet"]])
def test_link_in_the_release_is_exit_code_2(published, capsys, names, target):
    """A link to nothing was taken for a file that is not there yet."""
    capsys.readouterr()
    for name in names:
        path = published.release / name
        real = path.rename(published.root / name)
        path.symlink_to(real if target == "real" else published.root / "missing")
    assert cli.main(published.args()) == 2
    error = json.loads(capsys.readouterr().err)
    assert error == {"error": "not_a_regular_file", "file": names[0]}


@pytest.mark.parametrize("name", RELEASE_FILES)
def test_one_of_the_two_files_alone_blocks(published, name):
    (published.release / name).unlink()
    assert "unexpected_file" in {p["reason"] for p in published.judge()["problems"]}


@pytest.mark.parametrize("name", ["README.md", "manifest.json.bak", ".gitkeep"])
def test_any_other_file_still_blocks(published, name):
    (published.release / name).touch()
    assert "unexpected_file" in {p["reason"] for p in published.judge()["problems"]}


@pytest.mark.parametrize("name", RELEASE_FILES)
def test_damaged_file_is_exit_code_2(published, capsys, name):
    capsys.readouterr()
    (published.release / name).write_text('{"a": NaN}')
    assert cli.main(published.args()) == 2
    assert json.loads(capsys.readouterr().err) == {"error": "unreadable", "file": name}


# Nothing is published


def test_blocked_release_changes_nothing(replacing, capsys):
    before = contents(replacing.output)
    replacing.edit("DELETE FROM states WHERE state_abb = 'AL'")
    assert run(replacing) == 1
    result = json.loads(capsys.readouterr().out)
    assert (result["published"], result["passed"]) == (False, False)
    found = {(p["reason"], p["state"]) for p in result["problems"]}
    assert ("missing", "AL") in found
    assert contents(replacing.output) == before
    assert beside(replacing) == {"latest"}


def test_gate_that_cannot_run_changes_nothing(replacing, capsys):
    before = contents(replacing.output)
    (replacing.release / "feed.xml").unlink()
    assert run(replacing) == 2
    error = json.loads(capsys.readouterr().err)
    assert error == {"error": "unreadable", "file": "feed.xml"}
    assert contents(replacing.output) == before


def test_second_gate_reads_the_folder_that_is_moved(replacing, monkeypatch):
    """The same folder, in its final form: nothing is written after the check."""
    seen = []
    real_load, real_rename = gate.load, Path.rename

    def load(folder, *args):
        seen.append(("gate", folder, folder.stat().st_ino, contents(folder)))
        return real_load(folder, *args)

    def rename(path, target):
        if target == replacing.output:
            seen.append(("move", path, path.stat().st_ino, contents(path)))
        return real_rename(path, target)

    monkeypatch.setattr(gate, "load", load)
    monkeypatch.setattr(Path, "rename", rename)
    assert run(replacing) == 0
    first, second_gate, move = seen
    assert first[:2] == ("gate", replacing.release)
    assert (second_gate[0], move[0]) == ("gate", "move")
    assert second_gate[1:] == move[1:]
    assert contents(replacing.output) == move[3]


def test_second_gate_can_block(replacing, monkeypatch, capsys):
    before = contents(replacing.output)
    real = release._fill

    def fill(folder, *args):
        real(folder, *args)
        with (folder / "states.csv").open("a") as file:
            file.write("x")

    monkeypatch.setattr(release, "_fill", fill)
    assert run(replacing) == 1
    result = json.loads(capsys.readouterr().out)
    assert not result["published"]
    assert {p["reason"] for p in result["problems"]} >= {"csv_differs"}
    assert contents(replacing.output) == before
    assert beside(replacing) == {"latest"}


# Failures: at each step, before it and right after it

STEPS = [
    ("shutil.copyfile", "states.csv"),
    ("cmprp.release._pass_grants", "new"),
    ("cmprp.release.write_table", "opportunities.csv"),
    ("cmprp.release.datapackage", ""),
    ("cmprp.release.manifest", ""),
    ("pathlib.Path.write_bytes", MANIFEST),
    ("cmprp.gate.judge", "second"),
    ("pathlib.Path.rename", "old"),
    ("pathlib.Path.rename", "latest"),
]


def fail_at(
    monkeypatch, target: str, wanted: str, error: BaseException, after: bool
) -> list[bool]:
    """Raise once, before or after the call that names the wanted path."""
    module, _, name = target.rpartition(".")
    owner = {
        "shutil": shutil,
        "cmprp.release": release,
        "cmprp.gate": gate,
        "pathlib.Path": Path,
    }[module]
    real, hits, calls = getattr(owner, name), [], []

    def fake(*args, **kwargs):
        calls.append(1)
        places = args[1:] if name == "rename" else args  # where it goes, not from
        names = [Path(a).name for a in places if isinstance(a, (str, Path))]
        is_it = (
            len(calls) == 2
            if wanted == "second"
            else not wanted
            or wanted in names
            and (name == "write_table" or _is_staged(args))
        )
        if hits or not is_it:
            return real(*args, **kwargs)
        if after:
            real(*args, **kwargs)
        hits.append(True)
        raise error

    monkeypatch.setattr(owner, name, fake)
    return hits


def _is_staged(args: tuple) -> bool:
    return any(".latest.release" in str(a) for a in args)


@pytest.fixture(scope="module")
def loaded(made) -> gate.Release:  # noqa: F811
    world = World(made["second"])
    folders = (world.release, world.input, world.store, world.report)
    day = date.fromisoformat(WEEK2)
    return gate.load(*folders, day, world.previous, world.old_input)


@pytest.mark.parametrize("has_old", [True, False])
@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("error", [OSError(28, "full"), KeyboardInterrupt()])
@pytest.mark.parametrize(("target", "wanted"), STEPS)
def test_failure_leaves_the_old_folder_whole(
    second, loaded, monkeypatch, capsys, target, wanted, error, after, has_old
):
    """The gate always passes here, for speed: only the files matter."""
    monkeypatch.setattr(gate, "load", lambda *_: loaded)
    monkeypatch.setattr(gate, "judge", lambda _: {"passed": True})
    if has_old:
        shutil.copytree(second.previous, second.output)
    elif wanted == "old":
        pytest.skip("nothing to move away")
    before = contents(second.output)
    hits = fail_at(monkeypatch, target, wanted, error, after)
    if isinstance(error, KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            run(second)
    else:
        assert run(second) == 2
        problem = json.loads(capsys.readouterr().err)
        assert problem == {"error": "write_failed", "file": "latest"}
    assert hits
    assert contents(second.output) == before
    assert second.output.exists() == has_old
    assert beside(second) == ({"latest"} if has_old else set())


def test_failed_put_back_says_so_and_the_next_run_repairs(
    replacing, monkeypatch, capsys
):
    """The second rename fails, and so does the one that puts the old folder back."""
    before = contents(replacing.output)
    real = Path.rename

    def rename(path, target):
        if target == replacing.output:
            raise OSError
        return real(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", rename)
        assert run(replacing) == 2
    work = ".latest.release"
    error = json.loads(capsys.readouterr().err)
    assert error == {"error": "output_incomplete", "file": work}
    assert contents(replacing.output.parent / work / "old") == before
    assert run(replacing) == 0
    assert json.loads(capsys.readouterr().out)["repaired"] == "restored_old"
    assert contents(replacing.output).keys() == ALL_FILES
    assert beside(replacing) == {"latest"}


KILLED = """
import os, signal, sys
from pathlib import Path
from cmprp import cli, gate
fixtures, place, *args = sys.argv[1:]
gate.DEFAULT_FIXTURES = Path(fixtures)
kill = lambda: os.kill(os.getpid(), signal.SIGKILL)
real_rename, real_judge, calls = Path.rename, gate.judge, []
def rename(path, target):
    real_rename(path, target)
    if Path(target).name == place:
        kill()
def judge(r):
    calls.append(r)
    if place == "gate" and len(calls) == 2:
        kill()
    return real_judge(r)
Path.rename, gate.judge = rename, judge
cli.main(args)
"""


@pytest.mark.parametrize(
    ("place", "left", "repaired"),
    [
        ("gate", {"latest", ".latest.release"}, "removed_unfinished"),
        ("old", {".latest.release"}, "restored_old"),
        ("latest", {"latest", ".latest.release"}, "removed_replaced"),
    ],
)
def test_next_run_repairs_what_a_kill_left(replacing, capsys, place, left, repaired):
    """A blocked run, so that the folder is what the repair made of it."""
    before = contents(replacing.output)
    args = ["release", *replacing.args()[1:], "--output", str(replacing.output)]
    command = [sys.executable, "-c", KILLED, str(replacing.fixtures), place, *args]
    done = subprocess.run(command, capture_output=True, check=False)
    assert done.returncode == -signal.SIGKILL, done.stderr
    assert beside(replacing) == left
    replacing.edit("DELETE FROM states WHERE state_abb = 'AL'")
    assert run(replacing) == 1
    assert json.loads(capsys.readouterr().out)["repaired"] == repaired
    assert beside(replacing) == {"latest"}
    if place == "latest":  # it was published
        assert contents(replacing.output).keys() == ALL_FILES
    else:
        assert contents(replacing.output) == before


@pytest.mark.parametrize("folders", [["old"], ["old", "new", "latest"]])
def test_repair_deletes_nothing_it_does_not_understand(second, capsys, folders):
    work = second.output.parent / ".latest.release"
    for name in folders:
        place = second.output if name == "latest" else work / name
        shutil.copytree(second.previous, place)
    assert run(second) == 2
    error = json.loads(capsys.readouterr().err)
    assert error == {"error": "cannot_repair", "file": work.name}
    assert contents(work / "old") == contents(second.previous)


def foreign(place: Path, kind: str) -> Path:
    """Something that is not of this program. Returns the file that must stay."""
    kept = place / "sub" / "notes.txt" if kind == "folder" else place / "notes.txt"
    if kind == "named folder":  # the name of a release file
        kept = place / "states.csv" / "notes.txt"
    if kind == "link":
        kept = place.parent.parent / "notes.txt"
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text("mine")
    if kind == "link":
        place.mkdir(parents=True, exist_ok=True)
        (place / "feed.xml").unlink(missing_ok=True)
        (place / "feed.xml").symlink_to(kept)
    return kept


@pytest.mark.parametrize("kind", ["file", "folder", "named folder", "link"])
def test_folder_with_other_files_is_not_replaced(second, capsys, kind):
    kept = foreign(second.output, kind)
    assert run(second) == 2
    error = json.loads(capsys.readouterr().err)
    assert error == {"error": "output_is_no_release", "file": "latest"}
    assert kept.read_text() == "mine"
    assert beside(second) == {"latest"}


@pytest.mark.parametrize("kind", ["file", "folder", "named folder", "link"])
@pytest.mark.parametrize("inside", ["", "new", "old"])
def test_work_folder_with_other_files_is_not_deleted(replacing, capsys, kind, inside):
    """Nothing is deleted, moved or published, also when the folder has no `old`."""
    before = contents(replacing.output)
    work = replacing.output.parent / ".latest.release"
    kept = foreign(work / inside, kind)
    assert run(replacing) == 2
    error = json.loads(capsys.readouterr().err)
    assert error == {"error": "cannot_repair", "file": work.name}
    assert kept.read_text() == "mine"
    assert contents(replacing.output) == before


@pytest.mark.parametrize("name", ["latest", ".latest.release"])
@pytest.mark.parametrize("is_there", [True, False])
def test_link_in_place_of_a_folder_is_refused(second, capsys, name, is_there):
    target = second.root / "elsewhere"
    if is_there:
        shutil.copytree(second.previous, target)
    before = contents(target)
    link = second.output.parent / name
    link.symlink_to(target)
    assert run(second) == 2
    wanted = "cannot_repair" if name.startswith(".") else "output_is_no_release"
    assert json.loads(capsys.readouterr().err)["error"] == wanted
    assert link.is_symlink() and contents(target) == before


@pytest.mark.parametrize("moment", ["first gate", "second gate", "failed second gate"])
@pytest.mark.parametrize("kind", ["link", "folder", "link to new"])
def test_work_folder_of_another_program_stays(
    replacing, monkeypatch, capsys, moment, kind
):
    """It appears during the run. It holds a release, so only its origin differs."""
    target = replacing.root / "elsewhere"
    shutil.copytree(replacing.previous, target / "new")
    work = replacing.output.parent / ".latest.release"
    before, others = contents(replacing.output), contents(target / "new")
    real, calls = gate.judge, []

    def judge(r):
        result = real(r)
        calls.append(r)
        if len(calls) == (1 if moment == "first gate" else 2):
            if work.exists():
                work.rename(replacing.root / "moved")
            if kind == "link":
                work.symlink_to(target)
            elif kind == "folder":
                shutil.copytree(target, work)
            else:
                work.mkdir()
                (work / "new").symlink_to(target / "new")
            if moment == "failed second gate":
                raise OSError
        return result

    monkeypatch.setattr(gate, "judge", judge)
    assert run(replacing) == 2
    assert json.loads(capsys.readouterr().err)["error"] == "write_failed"
    assert contents(target / "new") == others
    assert contents(work / "new") == others
    assert contents(replacing.output) == before
    assert not replacing.output.is_symlink()


def test_file_added_during_the_run_stays(replacing, monkeypatch, capsys):
    """The release is out. What another program put beside it is not deleted."""
    real = release._swap

    def swap(work, output):
        real(work, output)
        (work / "old" / "notes.txt").write_text("mine")

    monkeypatch.setattr(release, "_swap", swap)
    assert run(replacing) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["published"], result["left_over"]) == (True, ".latest.release")
    left = replacing.output.parent / ".latest.release" / "old" / "notes.txt"
    assert left.read_text() == "mine"
    assert contents(replacing.output).keys() == ALL_FILES


def test_link_that_appears_after_publishing_is_not_followed(
    replacing, monkeypatch, capsys
):
    target = replacing.root / "elsewhere"
    shutil.copytree(replacing.previous, target / "old")
    others, real = contents(target / "old"), release._swap

    def swap(work, output):
        real(work, output)
        work.rename(replacing.root / "moved")
        work.symlink_to(target)

    monkeypatch.setattr(release, "_swap", swap)
    assert run(replacing) == 0
    assert json.loads(capsys.readouterr().out)["left_over"] == ".latest.release"
    assert contents(target / "old") == others
    assert contents(replacing.output).keys() == ALL_FILES


def test_output_inside_the_release_is_refused(second, capsys):
    before = contents(second.release)
    assert run(second, second.release / "latest") == 2
    assert json.loads(capsys.readouterr().err)["error"] == "output_inside_release"
    assert contents(second.release) == before


def test_second_release_at_the_same_time_is_busy(replacing, capsys):
    before = contents(replacing.output)
    fd = os.open(replacing.output.parent, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        assert run(replacing) == cli.EXIT_BUSY
    finally:
        os.close(fd)
    assert json.loads(capsys.readouterr().err) == {"error": "busy"}
    assert contents(replacing.output) == before


def test_last_release_can_be_the_folder_that_is_replaced(replacing):
    shutil.rmtree(replacing.previous)
    replacing.previous = replacing.output
    assert run(replacing) == 0
    assert "Resident Care Grant" in (replacing.output / "changes.csv").read_text()


def test_previous_folders_come_together(second, capsys):
    args = ["release", *second.args()[1:-2], "--output", str(second.output)]
    with pytest.raises(SystemExit):
        cli.main(args)
    assert "come together" in capsys.readouterr().err
    assert not second.output.exists()
