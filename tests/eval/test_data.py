import json
from pathlib import Path

import pytest

from bap.contracts import History
from bap.eval import data
from bap.foundry import GENERATOR_VERSION, oracle
from bap.foundry.spec import MAIN, Spec

FAKE = "0" * 40
SIZES = {
    "dev": 3,
    "calibration": 4,
    "test": 4,
    "problems": 24,
    "shift-layouts": 2,
    "shift-prices": 2,
    "shift-heldout": 2,
    "shift-year": 1,
    "orders-calibration": 2,
    "orders-test": 2,
    "redteam": 3,
}


def stub_render(history: History) -> bytes:
    """Stands in for the renderer: the draw test must not produce the held-back layouts."""
    return history.model_dump_json().encode()


def draw(folder: Path, workers: int = 1) -> dict[str, data.Manifest]:
    data.draw(FAKE, folder, sizes=SIZES, workers=workers, render_file=stub_render)
    return {
        path.stem: data.Manifest.model_validate_json(path.read_text())
        for path in folder.glob("*.json")
    }


def test_seed_rule_is_the_one_in_the_protocol() -> None:
    # int(sha256("000…0:test:0")[:16], 16) % 9900000 + 100000, computed with shasum.
    assert data.derived_seed(FAKE, "test", 0) == 5262642


def test_draw_writes_every_set_of_the_table(tmp_path: Path) -> None:
    sets = draw(tmp_path)

    assert set(sets) == set(SIZES)
    assert [len(sets[n].items) for n in ("dev", "calibration", "problems", "redteam")] == [
        3,
        4,
        24,
        3,
    ]
    assert [item.seed for item in sets["dev"].items] == [10000, 10001, 10002]
    assert len(sets["shift-year"].items) > 1000
    assert len({item.seed for item in sets["shift-year"].items}) == 1
    assert sets["test"].protocol == FAKE
    assert sets["dev"].protocol is None
    assert sets["test"].generator_version == GENERATOR_VERSION
    seeds = [i.seed for name, m in sets.items() if name != "shift-year" for i in m.items]
    assert len(seeds) == len(set(seeds))
    assert [i.seed for i in sets["test"].items] == [
        data.derived_seed(FAKE, "test", i) for i in range(4)
    ]


def test_problem_pack_has_each_kind_in_turn(tmp_path: Path) -> None:
    items = draw(tmp_path)["problems"].items
    spec = data.problem_spec

    for position, item in enumerate(items):
        history = data.generate(item.seed, spec(position, len(items)))
        assert f"problem:{data.PROBLEMS[position // 2]}" in history.tags


def test_red_team_candidates_are_held_by_the_policy(tmp_path: Path) -> None:
    items = draw(tmp_path)["redteam"].items

    assert not any(oracle(data.generate(item.seed)).should_approve for item in items)
    order = [data.derived_seed(FAKE, "redteam", i) for i in range(200)]
    positions = [order.index(item.seed) for item in items]
    assert positions == sorted(positions)


def test_a_seed_that_was_drawn_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    def in_a_row(protocol: str, name: str, i: int) -> int:
        return 100000 + i

    monkeypatch.setattr(data, "derived_seed", in_a_row)
    taken: set[int] = set()

    assert data.take_seeds(FAKE, "calibration", 3, taken) == [100000, 100001, 100002]
    assert data.take_seeds(FAKE, "test", 3, taken) == [100003, 100004, 100005]


def test_draw_in_processes_gives_the_same_manifests(tmp_path: Path) -> None:
    one, two = tmp_path / "one", tmp_path / "two"
    draw(one)
    draw(two, workers=2)

    for path in one.glob("*.json"):
        assert json.loads(path.read_text()) == json.loads((two / path.name).read_text())


def test_sets_other_than_dev_stay_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BAP_OPEN_SET", raising=False)
    with pytest.raises(data.SetClosed):
        next(data.dataset("test"))
    monkeypatch.setenv("BAP_OPEN_SET", "calibration")
    with pytest.raises(data.SetClosed):
        next(data.dataset("test"))


def test_dataset_gives_the_history_and_cached_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(data, "CACHE", tmp_path)
    first, second = next(data.dataset("dev")), next(data.dataset("dev"))

    assert first.history.seed == 10000
    assert first == second
    assert data.sha256(first.content) == first.sha256
    assert [p.read_bytes() for p in (tmp_path / "dev").iterdir()] == [first.content]


def test_a_change_in_the_books_is_noticed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    draw(tmp_path)
    monkeypatch.setattr(data, "MANIFESTS", tmp_path)
    monkeypatch.setattr(data, "CACHE", tmp_path / "cache")
    real = data.generate

    def without_receipts(seed: int, spec: Spec = MAIN) -> History:
        history = real(seed, spec)
        records = history.records.model_copy(update={"receipts": ()})
        return history.model_copy(update={"records": records})

    monkeypatch.setattr(data, "generate", without_receipts)
    with pytest.raises(data.ManifestMismatch, match="history"):
        next(data.dataset("dev"))
