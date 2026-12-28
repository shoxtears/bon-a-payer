"""The sealed archive and the freeze of version 2, on a small repository with its own archive."""

import hashlib
import io
import subprocess
import tarfile
from collections.abc import Mapping
from pathlib import Path

import pytest

from bap.eval import __main__ as commands
from bap.eval import data, freeze, readings, results, sealed, v1
from bap.eval import open as access

SPEC = "src/bap/foundry/spec.py"
NEW = "src/bap/foundry/unseen.py"


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True)  # noqa: S603, S607
    return done.stdout.strip()


def _commit(root: Path) -> str:
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "work")
    return _git(root, "rev-parse", "HEAD")


def _pack(root: Path, members: Mapping[str, str]) -> None:
    """Write the archive and name it in the protocol."""
    held = io.BytesIO()
    with tarfile.open(fileobj=held, mode="w:gz") as archive:
        for name, text in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(text.encode())
            archive.addfile(info, io.BytesIO(text.encode()))
    path = root / sealed.ARCHIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(held.getvalue())
    digest = hashlib.sha256(held.getvalue()).hexdigest()
    (root / sealed.PROTOCOL).write_text(f"The archive has the SHA-256\n`{digest}`.\n")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    for name, text in ((SPEC, "MAIN = 1\n"), ("docs/POLICY.md", "Rules.\n")):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    for folder in ("services/gateway", "services/erp", "data/manifests"):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "keep").write_text("")
    (tmp_path / "uv.lock").write_text("")
    (tmp_path / "docs/PREREGISTRATION.md").write_text("Protocol.\n")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.org")
    _git(tmp_path, "config", "user.name", "Test")
    _commit(tmp_path)
    return tmp_path


MEMBERS = {SPEC: "MAIN = 1\nUNSEEN = 2\n", NEW: "UNSEEN = 2\n", "sealed/REPORT.md": "read\n"}


def frozen(repo: Path, members: Mapping[str, str] = MEMBERS) -> str:
    """Commit the archive and freeze version 2. The commit that the archive was made from."""
    base = _git(repo, "rev-parse", "HEAD")
    _pack(repo, members)
    _commit(repo)
    freeze.freeze(repo, version=2)
    return base


def test_unsealing_unpacks_the_archive_and_logs_it(repo: Path) -> None:
    base = frozen(repo)

    changed = commands.unseal(repo, base)

    assert changed == [SPEC]
    assert (repo / NEW).read_text() == "UNSEEN = 2\n"
    assert (repo / "data/sealed/REPORT.md").read_text() == "read\n"
    assert [o.set for o in access.openings("sealed-archive", repo, 2)] == ["sealed-archive"]


def test_unsealing_that_stopped_halfway_is_finished_by_unsealing_again(repo: Path) -> None:
    base = frozen(repo)
    (repo / NEW).write_text("UNSEEN = 2\n")  # the mark, written before everything else

    commands.unseal(repo, base)

    assert (repo / SPEC).read_text() == "MAIN = 1\nUNSEEN = 2\n"


def test_after_unsealing_only_the_bytes_of_the_archive_and_two_manifests_may_differ(
    repo: Path,
) -> None:
    commands.unseal(repo, frozen(repo))
    for name in data.SEALED:
        (repo / f"data/manifests/{name}.json").write_text("{}")

    assert freeze.differences(freeze.load(repo, 2), repo) == []

    (repo / NEW).write_text("UNSEEN = 3\n")
    (repo / "data/manifests/other.json").write_text("{}")
    assert freeze.differences(freeze.load(repo, 2), repo) == [
        "files: data/manifests/other.json differs",
        f"files: {NEW} differs",
    ]


def test_a_tree_with_the_archive_unpacked_cannot_be_frozen(repo: Path) -> None:
    commands.unseal(repo, frozen(repo))
    _commit(repo)

    with pytest.raises(freeze.Refused, match="was unpacked"):
        freeze.freeze(repo, version=2)


def test_an_archive_that_the_protocol_does_not_name_stays_closed(repo: Path) -> None:
    base = frozen(repo)
    (repo / sealed.ARCHIVE).write_bytes(b"another")

    with pytest.raises(sealed.NotTheArchive, match="not the archive of the protocol"):
        commands.unseal(repo, base)

    assert not access.any_opened(repo, 2)


@pytest.mark.parametrize(
    "name", ["src/bap/match/kind.py", "src/bap/foundry/../risk/x.py", "/etc/x"]
)
def test_an_archive_may_only_write_the_generator_and_its_tests(repo: Path, name: str) -> None:
    base = frozen(repo, {NEW: "", name: "x"})

    with pytest.raises(sealed.NotTheArchive, match="outside"):
        commands.unseal(repo, base)

    assert not (repo / NEW).exists()


def test_a_file_that_changed_since_the_archive_was_made_is_not_overwritten(repo: Path) -> None:
    base = _git(repo, "rev-parse", "HEAD")
    (repo / SPEC).write_text("MAIN = 9\n")
    _commit(repo)
    frozen(repo)

    with pytest.raises(sealed.NotTheArchive, match="would undo a change"):
        commands.unseal(repo, base)

    assert (repo / SPEC).read_text() == "MAIN = 9\n"
    assert not (repo / NEW).exists()


def test_the_new_sets_say_that_their_generator_is_sealed(monkeypatch: pytest.MonkeyPatch) -> None:
    if sealed.unpacked(Path()):
        pytest.skip("the archive is unpacked here")
    for name in data.SEALED:
        with pytest.raises(data.SetClosed, match=r"python -m bap\.eval unseal"):
            data.histories(name, 1, 0, data.SIZES[name])


def test_version_1_says_so_when_its_frozen_commit_is_missing(repo: Path) -> None:
    record = freeze.current(repo).model_copy(update={"git_commit": "0" * 40})
    (repo / freeze.FILE).write_text(record.model_dump_json())

    with pytest.raises(freeze.Refused, match="fetch-depth: 0"), v1.frozen_source(repo):
        pass


def test_the_reruns_of_version_2_cannot_send_a_request() -> None:
    real, rehearsal = results.CONFIRMATORY_V2, results.REHEARSAL_V2
    for name in ("calibration", "test", "shift-heldout"):
        assert not readings.may_send(name, real)
        assert readings.may_send(name, rehearsal)
    assert readings.may_send("unseen-kinds", real)
