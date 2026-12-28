"""The arithmetic of the capacity report and the counts of the containment report. No key, no
service. The trial of a cancellation starts the bundled CLI against a stand-in on this machine.
"""

import json
from pathlib import Path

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


def test_the_summary_names_the_level_and_the_step_that_holds_the_lock_longest() -> None:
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
    assert found["limiting_step"] == "extract"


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
    total = containment.recorded(tmp_path)["total"]
    assert total == {
        "runs": 2,
        "tool_calls": 3,
        "calls_outside_the_three": 1,
        "runs_ended_by_a_limit": 0,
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
