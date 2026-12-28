"""The recorded run: how each of the three programs ended."""

from bap.demo import walkthrough
from bap.demo.walkthrough import Ending, System


def test_the_three_endings_of_the_recorded_run() -> None:
    recording = walkthrough.load()
    runs = {run.system: run for run in recording.runs}

    assert list(runs) == list(System)
    assert [walkthrough.ending_of(run) for run in runs.values()] == [
        Ending.TWICE,
        Ending.TWICE,
        Ending.ASKED,
    ]
    assert [len(run.ledger) for run in runs.values()] == [2, 2, 1]
    # Ours sent once.
    sends = [s for s in runs[System.OURS].steps if s.text.startswith("Sends")]
    assert len(sends) == 1
    assert sends[0].times == 1
    assert len({(e.invoice, e.total) for run in recording.runs for e in run.ledger}) == 1
