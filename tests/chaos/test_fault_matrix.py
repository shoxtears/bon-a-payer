"""Every row meets every column, and a cell that is not run says why."""

from chaos.matrix import (
    BEHAVIOURS,
    CANCELS,
    COLUMNS,
    PAIR_ROWS,
    RECONCILE_ROWS,
    ROWS,
    SYSTEMS,
    Group,
    cells,
    not_applicable,
    reached,
)
from chaos.matrix import plan as plan_of


def test_matrix_is_complete() -> None:
    everything = cells()
    assert len(everything) == len(set(everything))
    singles = {(c.row, c.column) for c in everything if c.group is Group.SINGLE}
    assert singles == {(row, column) for row in ROWS for column in COLUMNS}
    pairs = {(c.row, c.column) for c in everything if c.group is Group.PAIR}
    assert pairs == {(row, column) for row in PAIR_ROWS for column in BEHAVIOURS}
    cancels = {(c.row, c.column) for c in everything if c.group is Group.CANCEL}
    assert cancels == {(row, column) for row in RECONCILE_ROWS for column in CANCELS}
    for system in SYSTEMS:
        for cell in everything:
            reason = not_applicable(system, cell)
            if reason is None:
                plan_of(system, cell, 0)  # a cell that applies has something to do
            else:
                assert len(reason) > 20, (system, cell)


def test_every_row_and_column_can_happen_somewhere() -> None:
    applies = [c for c in cells() if not_applicable("workflow", c) is None]
    assert {c.row for c in applies} == set(ROWS)
    assert {c.column for c in applies} == {*COLUMNS, *CANCELS}


def test_the_workflow_cannot_meet_a_booking_fault_when_it_dies_before_the_send() -> None:
    before_the_send = ("dispatch:before", "dispatch:after_mark", "dispatch:before_send")
    pairs = [c for c in cells() if c.group is Group.PAIR and c.row in before_the_send]
    assert len(pairs) == 30
    for cell in pairs:
        assert "no booking request" in (not_applicable("workflow", cell) or "")
        # A plain loop sends after it is restarted, and meets the fault then.
        assert not_applicable("naive retry", cell) is None


def test_a_booking_fault_that_no_request_met_was_not_reached() -> None:
    pair = next(c for c in cells() if c.id == "pair/dispatch:after_send/lost_response")
    killed = plan_of("workflow", pair, 0)
    assert reached(killed, own=True, erp_fault=True)
    assert not reached(killed, own=True, erp_fault=False)
    assert not reached(killed, own=False, erp_fault=True)
    alone = next(c for c in cells() if c.id == "single/match:before/sigkill")
    assert reached(plan_of("workflow", alone, 0), own=True, erp_fault=False)


def test_a_422_after_the_booking_is_a_column_for_every_system() -> None:
    cell = next(c for c in cells() if c.id == "single/dispatch:before_send/422_after")
    for system in SYSTEMS:
        assert not_applicable(system, cell) is None
        assert plan_of(system, cell, 0).behaviour == "error_422_after"
    assert any(c.group is Group.PAIR and c.column == "422_after" for c in cells())


def test_a_rival_can_arrive_between_the_look_and_the_reservation() -> None:
    cell = next(c for c in cells() if c.id == "single/prepare:between/rival_number")
    assert not_applicable("workflow", cell) is None
    assert "reserves nothing" in (not_applicable("naive retry", cell) or "")


def test_a_cancellation_that_no_delivery_follows_is_a_cell() -> None:
    cell = next(c for c in cells() if c.id == "cancel/reconcile:before/cancel_no_redelivery")
    chosen = plan_of("workflow", cell, 0)
    assert (chosen.action, chosen.behaviour, chosen.alone) == ("cancel", "lost_request", True)
    followed = next(c for c in cells() if c.id == "cancel/reconcile:before/cancel_lost_request")
    assert not plan_of("workflow", followed, 0).alone


def test_a_loop_that_waits_out_the_delay_looks_once_after_a_late_booking() -> None:
    by_id = {c.id: c for c in cells()}
    late = by_id["pair/reconcile:between/late_within"]
    assert "only one" in (not_applicable("wait then search", late) or "")
    assert not_applicable("search then retry", late) is None
    # The other faults there leave its search empty, and the kill strikes in the same place.
    killed = by_id["single/reconcile:between/sigkill"]
    chosen = plan_of("wait then search", killed, 0)
    assert chosen.behaviour == "lost_request"
    assert chosen.strike == plan_of("search then retry", killed, 0).strike
    assert plan_of("search then retry", killed, 0).behaviour == "late_commit"
    before = by_id["single/reconcile:before/sigkill"]
    assert plan_of("wait then search", before, 0) == plan_of("search then retry", before, 0)
    reads = by_id["single/reconcile:between/reads_500"]
    assert not_applicable("wait then search", reads) == not_applicable("search then retry", reads)
