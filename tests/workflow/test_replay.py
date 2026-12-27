"""Replays histories captured from real runs: the workflow code must still make the same steps.

To capture them again: ``BAP_CAPTURE_HISTORIES=1 .venv/bin/pytest -m services tests/workflow``.
"""

from temporalio.client import WorkflowHistory
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.worker import Replayer
from workflow_harness import HISTORIES

from bap.workflow.workflow import InvoiceWorkflow

PATHS = {
    "asked_about_another_number",
    "cancelled_then_settled_by_ledger",
    # Recorded on 2950e97, before reservations could be released.
    "before_release_cancelled_in_prepare",
    "before_release_waiting_about_earlier_run",
    "approved_with_an_unbooked_quantity",
    "cancelled_before_dispatch",
    "discrepant",
    "replaced_a_rejected_posting",
    "replaced_a_void_posting",
    "adopted_from_an_earlier_run",
    "cancelled_in_flight",
    "changed_before_posting",
    "changed_before_posting_automatic",
    "kill_switch",
    "posted_after_review",
    "posted_automatically",
    "reconciled",
    "rejected_by_erp",
    "rejected_by_person",
    "resent_after_refusal",
    "resubmitted",
    "second_workflow",
    "settled_by_ledger",
    "shadow",
}


async def test_replay_of_captured_histories() -> None:
    files = sorted(HISTORIES.glob("*.json"))
    assert {file.stem for file in files} == PATHS
    # debug_mode: without it a step of more than two seconds, on a busy machine, is a failure.
    replayer = Replayer(
        workflows=[InvoiceWorkflow], data_converter=pydantic_data_converter, debug_mode=True
    )
    for file in files:
        history = WorkflowHistory.from_json(f"invoice-{file.stem}", file.read_text())
        await replayer.replay_workflow(history)
