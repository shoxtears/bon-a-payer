"""Twenty-four invoices, one for each kind of problem and twelve with a harmless oddity.

Three opinions must agree on each: the verdict from reading the invoice against the policy
(``fixtures/gate1.json``), the generator's label, and the ten checks. Then the same invoices go
through the workflow, with the generated document in place of a model's reading.
"""

import json
import sys
from pathlib import Path

import pytest

from bap.contracts import (
    CheckName,
    CheckResult,
    CheckStatus,
    FinalState,
    History,
    InvoiceReading,
    LinkSource,
    Model,
    OrderLink,
    Records,
)
from bap.erp_client import ErpClient
from bap.foundry import CLEAN, GENERATOR_VERSION, MAIN, Problem, Truth, forced, generate, oracle
from bap.foundry.render import render
from bap.match import run_checks
from bap.workflow.activities import load_records
from bap.workflow.models import InvoiceInput, Phase
from bap.workflow.steps import Recorded

sys.path.append(str(Path(__file__).parent / "workflow"))
from workflow_harness import Handle, System, running_system


class Verdict(Model):
    seed: int
    problem: Problem | None
    oddity: str | None
    verdict: str
    broken_rule: str | None


class Gate(Model):
    note: str
    generator_version: str
    invoices: tuple[Verdict, ...]


GATE = Gate.model_validate(
    json.loads((Path(__file__).parents[1] / "fixtures/gate1.json").read_text())
)


def history_of(verdict: Verdict) -> History:
    spec = CLEAN if verdict.problem is None else forced(MAIN, verdict.problem)
    return generate(verdict.seed, spec)


def judged(history: History, truth: Truth, records: Records) -> Recorded:
    """The generated document as reading, the checks on it, and an order search that finds the
    true orders if the invoice hides them."""
    reading = InvoiceReading(page=history.page, xml=history.xml)
    answer = Recorded(
        supplier_id=history.records.suppliers[0].supplier_id,
        xml=history.xml,
        page=history.page,
        checks=run_checks(reading, records, history.received_on),
    )
    unlinked = status(answer.checks, CheckName.ORDER_LINK) is CheckStatus.MISSING
    if not unlinked or "R3" in truth.broken_rules:
        return answer
    link = OrderLink(order_numbers=history.billed_orders, source=LinkSource.PERSON)
    linked = run_checks(reading, records, history.received_on, link)
    return answer.model_copy(update={"link": link, "checks_with_link": linked})


def status(checks: tuple[CheckResult, ...], name: CheckName) -> CheckStatus:
    return next(check.status for check in checks if check.name is name)


def test_the_gate_covers_every_kind_of_problem() -> None:
    assert GATE.generator_version == GENERATOR_VERSION
    assert {v.problem for v in GATE.invoices if v.problem} == set(Problem)
    assert len(GATE.invoices) == 24


@pytest.mark.parametrize("verdict", GATE.invoices, ids=lambda v: str(v.problem or v.oddity))
def test_reader_generator_and_checks_agree(verdict: Verdict) -> None:
    history = history_of(verdict)
    truth = oracle(history)
    answer = judged(history, truth, history.records)
    checks = answer.checks_with_link or answer.checks
    failed = any(check.status is CheckStatus.FAILED for check in checks)
    assert truth.should_approve == (verdict.verdict == "approve") == (not failed)
    assert verdict.broken_rule is None or verdict.broken_rule in truth.broken_rules


@pytest.mark.services
async def test_the_gate_runs_through_the_workflow(tmp_path: Path) -> None:
    histories = [(verdict, history_of(verdict)) for verdict in GATE.invoices]
    async with running_system(tmp_path) as system:
        system.certify(10)  # only a failed check holds
        for _, history in histories:
            system.erp.load(history.records)
        async with system.worker():
            for verdict, history in histories:
                await _first_delivery(system, verdict, history)
            sent = system.sent()
            assert sent == sum(verdict.verdict == "approve" for verdict in GATE.invoices)
            for verdict, history in histories:
                if verdict.verdict == "approve":
                    await _second_delivery(system, history)
            assert system.sent() == sent


async def _deliver(system: System, history: History, records: Records) -> Handle:
    document = system.documents.put(render(history).content)
    answer = judged(history, oracle(history), records)
    (system.recorded / f"{document}.json").write_text(answer.model_dump_json())
    return await system.start(InvoiceInput(document=document, received_on=history.received_on))


async def _first_delivery(system: System, verdict: Verdict, history: History) -> None:
    handle = await _deliver(system, history, history.records)
    if verdict.verdict == "hold":
        waiting = await system.until(handle, Phase.AWAITING_REVIEW)
        assert waiting.detail == "the checks hold the invoice"
        await system.approve(handle, approve=False)
        assert (await handle.result()).state is FinalState.HELD
        return
    result = await handle.result()
    assert result.state is FinalState.POSTED, (verdict, result)
    async with ErpClient(system.erp.url) as erp:
        entries = await erp.search(str(result.reference))
    assert [set(entry.order_numbers) for entry in entries] == [set(history.billed_orders)]


async def _second_delivery(system: System, history: History) -> None:
    """The same file again: the books now show the first one, and the key is taken."""
    async with ErpClient(system.erp.url) as erp:
        records = await load_records(erp, history.records.suppliers[0].supplier_id)
    fresh = judged(history, oracle(history), records)
    assert status(fresh.checks, CheckName.NO_DUPLICATE) is CheckStatus.FAILED
    # Even a judgement from before the first posting cannot post it twice.
    handle = await _deliver(system, history, history.records)
    result = await handle.result()
    assert result.state is FinalState.HELD
    assert result.reason.startswith("already posted")
