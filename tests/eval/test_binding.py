import gzip
from pathlib import Path

from bap.eval.binding import runs


def stored(folder: Path, name: str, line: str) -> None:
    with gzip.open(folder / f"{name}.jsonl.gz", "wt", encoding="utf-8") as out:
        out.write(line + "\n")


def test_only_runs_of_the_extraction_arms_are_read(tmp_path: Path) -> None:
    for name in (
        "dev-final-llm-text-claude-haiku-5-5",
        "dev-final-llm-vision-claude-haiku-5-5",
        "dev500-rules",
        "best500-llm-text-claude-opus-5-6",
        "dev500-docling+llm-claude-haiku-5-5",
    ):
        stored(tmp_path, name, '{"seed": 10000, "doc": {}}')
    stored(tmp_path, "dev-pipeline", '{"seed": 10000, "decisions": []}')

    found, chosen = runs(tmp_path)

    assert "dev-pipeline" not in found
    assert len(found) == 5
    assert chosen == [
        "dev-final-llm-text-claude-haiku-5-5",
        "dev-final-llm-vision-claude-haiku-5-5",
    ]
