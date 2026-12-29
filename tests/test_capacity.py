"""The arithmetic of the capacity report and the counts of the containment report. No key, no
service. The trial of a cancellation starts the bundled CLI against a stand-in on this machine.
"""

import json
from pathlib import Path

from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent

from ops.capacity import capacity, containment


def test_percentiles_are_linear_between_ranks() -> None:
    values = [4.0, 1.0, 3.0, 2.0]
    assert capacity.percentile(values, 50) == 2.5
    assert capacity.percentile(values, 100) == 4.0
    assert capacity.percentile([7.0], 95) == 7.0


def test_eight_in_parallel_has_to_bring_fifteen_percent_over_four() -> None:
    assert capacity.recommend({4: 100.0, 8: 114.9}) == 4
    assert capacity.recommend({4: 100.0, 8: 116.0}) == 8


def test_the_order_of_runs_follows_the_seed_and_holds_every_run_once() -> None:
    runs = capacity.schedule(7, (1, 4, 8), 3)
    assert runs == capacity.schedule(7, (1, 4, 8), 3)
    assert sorted(runs) == [(p, r) for p in (1, 4, 8) for r in range(3)]


def test_a_finished_run_is_not_done_again_and_a_cut_line_is(tmp_path: Path) -> None:
    results = tmp_path / "runs.jsonl"
    row = {"parallel": 4, "repeat": 1, "invoices": 100, "commit": "abc"}
    other = row | {"repeat": 2, "commit": "old"}
    results.write_text(f'{json.dumps(row)}\n{json.dumps(other)}\n{{"parallel": 8, "rep')
    assert list(capacity.finished(results, "abc", 100)) == [(4, 1)]


def test_the_lock_is_called_the_limit_only_when_it_is_almost_always_held() -> None:
    def run(parallel: int, per_minute: float) -> dict[str, object]:
        return {
            "parallel": parallel,
            "per_minute": per_minute,
            "p50_s": 1.0,
            "p95_s": 2.0,
            "pdf_lock_busy_share": 0.9,
            "oldest_waiting_activity_s": 0.1,
            "pdf_lock": {"parse": {"held_s": 1.0}, "extract": {"held_s": 5.0}},
            "peak_memory_mib": {"worker": 300.0},
        }

    found = capacity.summary([run(4, 40.0), run(8, 42.0)])
    assert found["recommended_parallel"] == 4
    assert found["longest_pdf_lock_step"] == "extract"
    assert found["pdf_lock_busy_share_at_4"] == 0.9
    assert "extract" in str(found["limit"])

    idle = run(4, 40.0) | {"pdf_lock_busy_share": 0.5}
    found = capacity.summary([idle, run(8, 42.0)])
    assert found["longest_pdf_lock_step"] == "extract"
    assert "limit" not in found


def test_a_retried_activity_counts_its_attempts_and_no_waiting_time() -> None:
    def event(number: int, kind: EventType.ValueType, second: int) -> HistoryEvent:
        made = HistoryEvent(event_id=number, event_type=kind)
        made.event_time.FromSeconds(second)
        return made

    events: list[HistoryEvent] = []
    for first, attempt, began in ((1, 1, 12), (4, 3, 60)):
        scheduled = event(first, EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED, 10)
        scheduled.activity_task_scheduled_event_attributes.activity_type.name = "extract"
        started = event(first + 1, EventType.EVENT_TYPE_ACTIVITY_TASK_STARTED, began)
        started.activity_task_started_event_attributes.scheduled_event_id = first
        started.activity_task_started_event_attributes.attempt = attempt
        done = event(first + 2, EventType.EVENT_TYPE_ACTIVITY_TASK_COMPLETED, began + 1)
        done.activity_task_completed_event_attributes.scheduled_event_id = first
        events += [scheduled, started, done]
    found: dict[str, dict[str, float]] = {}
    capacity.add_activities(events, found)
    assert found["extract"] == {
        "count": 2,
        "attempts": 4,
        "retried": 1,
        "run_s": 2,
        "wait_s": 2,
        "max_wait_s": 2,
    }


def test_the_copy_of_a_run_is_other_bytes_and_the_same_invoice() -> None:
    pdf = b"%PDF-1.7\nbody\nstartxref\n9\n%%EOF\n"
    assert capacity.resent(pdf, "a") != capacity.resent(pdf, "b")
    assert capacity.resent(pdf, "a").endswith(b"startxref\n9\n%%EOF\n")
    assert capacity.resent(b"<Invoice/>", "a").startswith(b"<Invoice/>")


def test_recorded_runs_count_calls_and_refusals_with_their_denominators(tmp_path: Path) -> None:
    folder = tmp_path / "set" / "model"
    folder.mkdir(parents=True)
    call: dict[str, object] = {"name": "mcp__erp__get_order", "input": {}}
    old: dict[str, object] = {
        "model": "m",
        "prompt_sha256": "p",
        "answer": "",
        "tool_calls": [call],
    }
    new: dict[str, object] = old | {
        "tool_calls": [call, call | {"name": "Bash"}],
        "refused_reads": [call],
    }
    (folder / "1.json").write_text(json.dumps(old))
    (folder / "2.json").write_text(json.dumps(new))
    (folder / "3.json").write_text(json.dumps(old | {"error": "output token limit"}))
    found = containment.recorded(tmp_path)
    assert found["endings"] == {"no error": 2, "output token limit": 1}
    assert "do not show" in str(found["cancellations"])
    assert found["total"] == {
        "runs": 3,
        "tool_calls": 4,
        "calls_outside_the_three": 1,
        "runs_that_note_refusals": 1,
        "tool_calls_in_those": 2,
        "refused_reads": 1,
    }


async def test_every_tool_refuses_another_suppliers_records(tmp_path: Path) -> None:
    found = await containment.refused_on_purpose(tmp_path)
    assert found == {"attempts": 3, "refused": 3, "noted": 3}


async def test_a_cancelled_agent_leaves_no_process_and_stops_asking(tmp_path: Path) -> None:
    found = await containment.cancellation(tmp_path, "tool loop")
    assert int(str(found["processes_before"])) >= 3  # the CLI, its watcher and the tools
    assert found["processes_at_the_end"] == 0
    # The SDK gives the CLI 5 s to end by itself, and it goes on asking meanwhile.
    assert float(str(found["last_request_after_s"])) < 8


async def test_a_shell_that_a_model_asks_for_does_not_run(tmp_path: Path) -> None:
    found = await containment.forbidden_tool(tmp_path)
    assert found["ran"] == 0
    assert "Bash" not in str(found["tools_offered_to_the_model"])
