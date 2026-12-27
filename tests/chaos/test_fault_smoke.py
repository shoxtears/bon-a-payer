"""A few cells on the real stack, with real kills. Needs the compose services (``make up``)."""

from pathlib import Path

import pytest

from chaos import runner
from chaos.judge import Outcome
from chaos.matrix import SYSTEMS, Group

CELLS = (
    "single/receive:after/sigkill",
    "single/dispatch:before_send/late_beyond",
    "pair/dispatch:after_send/lost_response",
    "pair/dispatch:before_send/late_beyond",
    "single/prepare:before/rival_number",
    "cancel/reconcile:before/cancel_lost_request",
)


@pytest.mark.chaos
async def test_smoke_cells_with_real_kills(tmp_path: Path) -> None:
    todo = runner.jobs(dict.fromkeys(Group, 1), CELLS)
    # The loops have no run to cancel.
    assert len(todo) == len(CELLS) * len(SYSTEMS) - 2
    results = tmp_path / "runs.jsonl"

    measured = await runner.run(todo, 3, results, "smoke")

    assert measured.errors == 0
    records = runner.finished(results, "smoke").values()
    assert len(records) == len(todo)
    assert all(r["struck"] and not r["stuck"] for r in records), list(records)
    assert sum(int(str(r["kills"])) for r in records) >= 3 * len(SYSTEMS)
    ours = {str(r["cell"]): r["outcome"] for r in records if r["system"] == "workflow"}
    assert ours["single/receive:after/sigkill"] == Outcome.POSTED_ONCE
    assert ours["single/dispatch:before_send/late_beyond"] == Outcome.UNRESOLVED
    assert ours["pair/dispatch:after_send/lost_response"] == Outcome.POSTED_ONCE
    assert ours["pair/dispatch:before_send/late_beyond"] == Outcome.UNRESOLVED
    assert ours["cancel/reconcile:before/cancel_lost_request"] == Outcome.UNRESOLVED
    assert not any(r["breaches"] for r in records if r["system"] == "workflow"), list(records)
    # The same matrix catches a loop that sends again: the judge is not blind.
    assert any(r["outcome"] == Outcome.DUPLICATE for r in records if r["system"] != "workflow")
