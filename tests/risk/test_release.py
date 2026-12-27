from pathlib import Path

import bap
from bap.risk.release import DECIDES, differences, release


def package(root: Path) -> Path:
    for name in DECIDES:
        path = root / name
        if path.suffix != ".py":
            path = path / "code.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n")
    (root / "extract" / "prompts").mkdir()
    (root / "extract" / "prompts" / "llm-text.txt").write_text("Read it.\n")
    return root


def test_every_named_part_exists_in_the_package() -> None:
    assert [n for n in DECIDES if not (Path(bap.__file__).parent / n).exists()] == []


def test_a_release_is_the_same_until_something_that_decides_changes(tmp_path: Path) -> None:
    root = package(tmp_path)
    before = release(root)

    (root / "workflow" / "worker.py").write_text("x = 2\n")
    (root / "match" / "__pycache__").mkdir()
    (root / "match" / "__pycache__" / "code.pyc").write_bytes(b"0")
    assert differences(before, release(root)) == []

    (root / "extract" / "prompts" / "llm-text.txt").write_text("Read all of it.\n")
    assert differences(before, release(root)) == [
        "the code that decides differs",
        "prompts: extract/prompts/llm-text.txt differs",
    ]


def test_models_and_calibration_data_are_named() -> None:
    now = release().model_copy(update={"calibration_data": "a"})
    then = now.model_copy(update={"models": {"extraction": "other"}, "calibration_data": "b"})

    assert differences(now, then) == [
        "models: extraction differs",
        "models: order_agent differs",
        "the calibration data differs",
    ]
    assert differences(now, release()) == []
