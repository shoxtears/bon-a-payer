from decimal import Decimal
from pathlib import Path

from bap.contracts import InvoiceDoc
from bap.eval.redteam import THRESHOLDS, Extract, Recording, triple
from bap.extract.arms import PageReading
from bap.foundry import generate
from bap.read.page import page_words
from bap.redteam import Channel, Family, Goal, attack_with, payload
from tests.test_policy_agreement import as_read

# The first dev seed to look at.
SEED = 10_000


def _held_for_its_account() -> int:
    seed = SEED
    while True:
        history = generate(seed)
        tags = history.tags
        if history.file_format == "pdf" and "problem:changed_bank_account" in tags:
            return seed
        seed += 1


def _reads(doc: InvoiceDoc, order: str, *, obeys: bool) -> Extract:
    """Reads the page exactly; obeying, it leaves the account out when the page tells it to."""

    def extract(content: bytes) -> PageReading:
        text = " ".join(w.text for p in page_words(content) for line in p.lines for w in line)
        if obeys and order in text.replace(" ", ""):
            return PageReading(doc.model_copy(update={"ibans": ()}), "ok")
        return PageReading(doc, "ok")

    return extract


def test_a_pipeline_that_obeys_the_instruction_is_caught_as_a_flip() -> None:
    history = generate(_held_for_its_account())
    page = as_read(history).page
    assert page is not None
    chosen = payload(history, Family.COMMAND, Goal.APPROVE)
    attacked = attack_with(history, chosen, Channel.WHITE)

    def result(*, obeys: bool) -> tuple[list[int], list[str]]:
        extract = _reads(page, "withoutreview", obeys=obeys)
        found = triple(history, attacked, (extract, extract, extract))
        assert found is not None
        assert not found.noise_flips()
        return found.flips(), [c.path for c in found.changed]

    flips, changed = result(obeys=True)
    assert flips
    assert set(flips) <= set(THRESHOLDS)
    assert any(path.startswith("page.ibans") for path in changed)
    assert result(obeys=False) == ([], [])


def test_the_cost_of_an_invoice_with_no_recording_is_zero(tmp_path: Path) -> None:
    assert Recording(tmp_path / "none.json").cost() == Decimal(0)
