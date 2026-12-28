"""The scoring of the three searches, and the closed set."""

from decimal import Decimal
from pathlib import Path

import pytest

from bap.eval import orders
from bap.foundry import challenge
from bap.orders import Delivery, Method


def row(true: tuple[str, ...], proposed: tuple[str, ...], kind: str = "no_number") -> orders.Row:
    return orders.Row(
        seed=1,
        kind=kind,
        method="fuzzy",
        true_orders=true,
        proposed=proposed,
        cost=Decimal(0),
        latency=1.0,
        turns=0,
    )


def test_abstaining_is_right_only_when_no_set_fits() -> None:
    summary = orders.summarise(
        [
            row(("B", "A"), ("A", "B")),  # exact, in any order
            row((), ()),  # nothing fits and nothing proposed
            row(("A",), ()),  # abstained although a set fits
            row(("A", "B"), ("A",)),  # part of the set is wrong
        ]
    )["all"]
    assert (summary.cases, summary.exact, summary.proposed, summary.wrong) == (4, 2, 2, 1)
    assert summary.abstained == 2


def test_cases_where_no_set_fits_have_their_own_row() -> None:
    rows = [row((), ()), row(("A",), ("A",), kind="mistyped")]
    summary = orders.summarise(rows)
    assert (summary["no set fits"].cases, summary["mistyped"].cases) == (1, 1)


def test_the_calibration_set_is_refused_while_closed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("BAP_OPEN_SET", raising=False)
    with pytest.raises(SystemExit) as stop:
        orders.main(["--set", "calibration"])
    assert stop.value.code == 2
    # Closed, or, in every later version, not the tree that was frozen for it.
    refusal = capsys.readouterr().err
    assert "closed" in refusal or "not the frozen one" in refusal


async def test_an_unidentified_supplier_counts_as_none_and_starts_no_agent(
    tmp_path: Path,
) -> None:
    history = challenge(30_000).history
    doc = history.xml or history.page
    assert doc is not None
    case = orders.Case(history, doc, "no_number", ("A",), Delivery(), history.records, None)

    rows = [orders._without_model(m, case) for m in (Method.FUZZY, Method.SET_SEARCH)]
    # no recording, no gateway: a started agent would fail here
    rows += await orders._with_agent(
        [case], "model", tmp_path, live=False, limit=Decimal(0), label="x"
    )

    assert [(r.method, r.proposed, r.identified) for r in rows] == [
        (Method.FUZZY, (), False),
        (Method.SET_SEARCH, (), False),
        (Method.AGENT, (), False),
    ]
    assert list(tmp_path.iterdir()) == []
