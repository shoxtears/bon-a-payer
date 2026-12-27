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
