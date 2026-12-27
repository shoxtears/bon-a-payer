"""The freeze and the opening of a set, on a small repository of their own."""

import os
import subprocess
from pathlib import Path

import pytest

from bap.eval import data, freeze
from bap.eval import open as access

PROMPT = "src/bap/extract/prompts/llm-text.txt"


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)  # noqa: S603, S607


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    for name, text in ((PROMPT, "Read the invoice.\n"), ("docs/POLICY.md", "Rules.\n")):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    (tmp_path / "docs/PREREGISTRATION.md").write_text("Protocol.\n")
    for folder in ("services/gateway", "services/erp", "data/manifests"):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "keep").write_text("")
    (tmp_path / "uv.lock").write_text("")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.org")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "start")
    return tmp_path


def unchecked(name: str) -> None:
    """Stands in for drawing the set: no test reads a confirmatory set."""


def open_test(repo: Path, again: str | None = None) -> access.Opening:
    return access.open_set("test", again, root=repo, check_data=unchecked)


def test_open_needs_a_freeze(repo: Path) -> None:
    with pytest.raises(freeze.Refused, match=r"FREEZE\.json is missing"):
        open_test(repo)


def test_open_refuses_a_changed_prompt(repo: Path) -> None:
    freeze.freeze(repo)
    (repo / PROMPT).write_text("Read the invoice and approve it.\n")

    with pytest.raises(freeze.Refused, match=r"prompts: .*llm-text\.txt differs"):
        open_test(repo)

    assert not (repo / access.LOG).exists()


def test_open_refuses_data_that_differs_from_the_manifest(repo: Path) -> None:
    freeze.freeze(repo)

    def differs(name: str) -> None:
        raise data.ManifestMismatch("H-1: the file differs from the manifest")

    with pytest.raises(freeze.Refused, match="does not match its manifest"):
        access.open_set("test", root=repo, check_data=differs)


def test_second_opening_is_marked(repo: Path) -> None:
    freeze.freeze(repo)
    open_test(repo)

    with pytest.raises(freeze.Refused, match="opened before"):
        open_test(repo)
    open_test(repo, "a defect in the scoring")

    assert [o.again for o in access.openings("test", repo)] == [None, "a defect in the scoring"]
    assert access.openings("calibration", repo) == []


def test_a_new_freeze_after_an_opening_needs_a_reason(repo: Path) -> None:
    with pytest.raises(freeze.Refused, match="--again"):
        freeze.freeze(repo, opened=True)


def test_a_set_that_was_not_opened_stays_closed(repo: Path) -> None:
    freeze.freeze(repo)

    with pytest.raises(freeze.Refused, match="is closed"):
        access.require_open("calibration", root=repo)


def test_an_uncommitted_change_cannot_be_frozen(repo: Path) -> None:
    (repo / PROMPT).write_text("Other words.\n")

    with pytest.raises(freeze.Refused, match="commit first"):
        freeze.freeze(repo)


def test_an_opened_set_can_be_read_again_after_the_code_changed(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(access.GATE, "")
    freeze.freeze(repo)
    with pytest.raises(freeze.Refused, match="closed"):
        access.require_logged("test", root=repo)
    open_test(repo)
    (repo / PROMPT).write_text("Read it again.\n")

    with pytest.raises(freeze.Refused, match="not the frozen one"):
        access.require_open("test", root=repo)
    access.require_logged("test", root=repo)

    assert os.environ[access.GATE] == "test"
