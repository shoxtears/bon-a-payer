"""The scoring of the three searches, and the closed set."""

from decimal import Decimal

import pytest

from bap.eval import orders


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
    assert "closed" in capsys.readouterr().err
