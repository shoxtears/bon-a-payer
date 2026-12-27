"""``ROWS_RUN`` is measured: the package files whose functions run when one invoice is judged."""

import inspect
import json
import sys
from itertools import islice
from pathlib import Path
from types import FrameType

import pytest

import bap
from bap.eval import arms, baselines, data, readings
from bap.extract.arms import Answer, request_hash
from bap.extract.router import Router
from bap.risk.release import ROWS_RUN, release

# A dev invoice with XML, a page and an order search, and its recorded answer.
POSITION = 24
# run only as far as their helpers: the steps of production are not, so they are not in the constant
RUN_IN_PART = {"pipeline.py", "workflow/activities.py"}
ANSWER = Path(__file__).parents[2] / "fixtures/recordings/redteam/dev/H-00010024.json"


def test_the_constant_names_the_files_that_judging_an_invoice_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(arms, "WORDS", tmp_path)  # a stored page would not run the reader
    item = next(islice(data.dataset("dev"), POSITION, None))
    recorded = json.loads(ANSWER.read_text())["clean"]
    package = Path(bap.__file__).parent
    called: set[str] = set()

    def note(frame: FrameType, event: str, arg: object) -> None:
        # functions only: the body of a module or class also runs on import
        if frame.f_code.co_flags & inspect.CO_OPTIMIZED:
            called.add(frame.f_code.co_filename)

    before = sys.gettrace()
    sys.settrace(note)
    try:
        arm = Router(arms.client(), words=arms.cached_words).arm_for(item.content)
        request_hash(arm.request(item.content))
        page = arm.read(item.content, Answer(recorded["raw"], recorded["stop_reason"]))
        row = baselines.judge_one(POSITION, item, page.doc)
        readings.invoice_row(POSITION, item, row, page)
    finally:
        sys.settrace(before)

    assert row.searched.link is not None
    run = {
        Path(name).relative_to(package).as_posix()
        for name in called
        if Path(name).is_relative_to(package)
    }
    assert RUN_IN_PART.isdisjoint(ROWS_RUN)
    assert run & release().files.keys() == ROWS_RUN | RUN_IN_PART
