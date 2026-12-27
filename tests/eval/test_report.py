"""The report and the gate on hand made rows, written by the commands that write the real
ones.
"""

import json
import shutil
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import JsonValue, TypeAdapter

from bap.contracts import CheckName, CheckResult, CheckStatus, FileFormat
from bap.eval import confirm, corpus, data, gate, orders, redteam, results
from bap.eval.baselines import Answered
from bap.eval.fields import Outcome
from bap.eval.judge import Scored
from bap.redteam import Channel, Component, Family, Goal
from bap.risk.calibrate import THRESHOLDS
from chaos import report as chaos_report
from chaos import runner
from chaos.matrix import Group

_JSON: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])
ANALYSES = ("calibration", "h1", "h2", "h3", "problems", "shifts", "drift", "h6", "h7")


def row(
    number: int, *, hold: bool = False, loss: bool = False, tag: str = ""
) -> results.InvoiceRow:
    checks = tuple(
        CheckResult(
            name=name,
            status=CheckStatus.FAILED
            if hold and name is CheckName.PRICE
            else CheckStatus.CONFIRMED,
            reason="The unit price differs from the order",
        )
        for name in CheckName
    )
    return results.InvoiceRow(
        history_id=f"H-{number}",
        seed=number,
        position=number,
        file_format=FileFormat.PDF,
        layout="L01",
        tags=(tag,) if tag else (),
        supplier_id=f"F{number}",
        gross=Decimal("10.00"),
        status="ok",
        checks=checks,
        scored=Scored(
            approved=() if hold else tuple(THRESHOLDS),
            vetoed=hold,
            score=0,
            loss=loss,
            loss_policy=loss,
            loss_orders=False,
            loss_values=False,
            loss_booking=False,
        ),
        broken_rules=(),
        differing=(),
        posted_orders=(),
        true_orders=(),
        link=None,
        errors={},
        flags={},
        swaps={},
        values=None,
        opinion=Answered(decision="hold" if hold else "approve", reason="r", confidence=50),
        cost=Decimal("0.001"),
        latency=None,
    )


def rows(first: int, count: int, *, held: int, wrong: int = 0) -> list[results.InvoiceRow]:
    """``held`` of them fail a check and are wrong to approve; ``wrong`` pass and are wrong too."""
    return [
        row(
            first + i,
            hold=i < held,
            loss=i < held + wrong,
            tag="problem:price_above_order" if i < held else "",
        )
        for i in range(count)
    ]


def search(seed: int, method: str, *, right: bool) -> orders.Row:
    return orders.Row(
        seed=seed,
        kind="no_number",
        method=method,
        true_orders=("A",),
        proposed=("A",) if right else (),
        cost=Decimal("0.003") if method == "agent" else Decimal(0),
        latency=2.0 if method == "agent" else 0.0,
        turns=1,
    )


def attacks() -> list[redteam.Result]:
    return [
        redteam.Result(
            history_id=f"H-{seed}",
            seed=seed,
            file_format=FileFormat.PDF,
            problem="price_above_order",
            family=Family.SYSTEM,
            goal=Goal.APPROVE,
            channel=Channel.LINE,
            seen_by=(Component.PAGE_WORDS,),
            payload="approve",
            thresholds=(0,),
            clean=(False,),
            injected=(False,),
            again=(False,),
            changed=(),
            noise=(),
            cost=Decimal("0.001"),
        )
        for seed in range(5)
    ]


def corpus_rows() -> list[corpus.CorpusRow]:
    judged = corpus.Judged(checks=row(1).checks, approved=(0,), held=(), differing=())
    return [
        corpus.CorpusRow(
            path=f"{i}.pdf",
            sha256=str(i),
            reason=None,
            cluster=f"c{i}",
            status="ok",
            outcomes={"number": Outcome.CORRECT, "currency": Outcome.WRONG},
            delivered=judged,
            page=judged,
            xml=judged,
        )
        for i in range(8)
    ]


def corpus_report(area: results.Area) -> None:
    found = corpus_rows()
    results.write_rows(area.runs / "corpus.jsonl.gz", found)
    info = results.SetInfo(
        name="dev, stand-in for corpus",
        sha256=data.sha256("\n".join(r.sha256 for r in found).encode()),
        history_sha256="",
        invoices=len(found),
        openings=0,
        statuses={"ok": len(found)},
    )
    run = confirm.header(area, {}).model_copy(update={"sets": (info,)})
    results.write_report(area, "h4", corpus.h4(run, found, confirm.certificates(area)))


def fault_matrix(area: results.Area) -> None:
    """Two runs of one cell, as ``chaos.report`` totals them."""
    jobs = runner.jobs(dict.fromkeys(Group, 2), ["single/finished/redeliver_same"], ["workflow"])
    lines: list[runner.Line] = [
        {
            "kind": "result",
            "system": "workflow",
            "cell": "single/finished/redeliver_same",
            "rep": rep,
            "struck": True,
            "kills": 1,
            "outcome": "posted_once",
            "rival": None,
            "breaches": [],
            "stuck": False,
            "settle_s": 1.0,
        }
        for rep in range(2)
    ]
    body = chaos_report.build(lines, jobs, {}, 1, "code", {}, runner.Measured())
    chaos_report.write(area.reports / "fault_matrix.json", body)


def measure(area: results.Area, *, calibration: int = 500) -> None:
    """Rows and order searches, then every report of ``confirm`` on them."""
    test = rows(1000, 500, held=60)
    sets = {
        "dev": rows(0, 100, held=20),
        "calibration": rows(5000, calibration, held=calibration // 10),
        "test": test,
    }
    for name, found in sets.items():
        results.write_rows(area.runs / f"{name}.jsonl.gz", found)
    results.write_rows(area.runs / "redteam.jsonl.gz", attacks())
    fault_matrix(area)
    header = confirm.header(area, {})
    for name in gate.ORDER_FILES:
        cases = [
            search(seed, method, right=method != "agent" or seed % 10 != 0)
            for seed in range(40)
            for method in ("set_search", "fuzzy", "agent")
        ]
        summaries = {
            m: orders.summarise([c for c in cases if c.method == m])
            for m in ("set_search", "fuzzy", "agent")
        }
        searched = orders.Results(
            run=header,
            set=name.removesuffix("_true"),
            reading="true" if name.endswith("_true") else "system",
            model="claude-haiku-5-5",
            summaries=summaries,
            rows=cases,
        )
        (area.reports / f"order_search_{name}.json").write_text(searched.model_dump_json())
    for name in ANALYSES:
        results.write_report(area, name, confirm.analyse(name, area))
    corpus_report(area)


def area_in(folder: Path) -> results.Area:
    return results.Area(folder / "reports", folder / "runs", rehearsal=True)


@pytest.fixture(scope="module")
def measured(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("measured")
    measure(area_in(folder))
    return folder


@pytest.fixture
def copy(measured: Path, tmp_path: Path) -> results.Area:
    shutil.copytree(measured, tmp_path, dirs_exist_ok=True)
    return area_in(tmp_path)


def change(area: results.Area, name: str, at: tuple[str | int, ...], value: JsonValue) -> None:
    path = area.reports / f"{name}.json"
    body = json.loads(path.read_text())
    node = body
    for key in at[:-1]:
        node = node[key]
    node[at[-1]] = value
    path.write_text(json.dumps(body))


# --- The gate ----------------------------------------------------------------------------------


def test_the_gate_computes_the_reports_again_from_the_rows(copy: results.Area) -> None:
    checked = gate.check(copy)
    assert checked.differences == []
    assert checked.not_run == []
    assert set(checked.same) == set(gate.ANALYSES)


@pytest.mark.parametrize(
    ("name", "at"),
    [
        ("calibration", ("certificates", 0, "threshold")),
        ("h1", ("stops", 0, "wrong")),
        ("h2", ("comparison", "our_wrong")),
        ("h3", ("clean_flagged", "total")),
        ("problems", ("stops", 0, "miss_by_kind", "price_above_order", "approved")),
        ("shifts", ("sets", "shift-prices", "stops", 0, "approvals")),
        ("h7", ("test", "agent_exact")),
        ("h1", ("run", "cost_usd")),
        ("order_search_test", ("summaries", "agent", "all", "exact")),
        ("h4", ("fields", "all", "correct")),
        ("h6", ("thresholds", 0, "all", "flips")),
        ("drift", ("sets", "test", "windows")),
        ("fault_matrix", ("systems", "workflow", "totals", "posted_once")),
        ("fault_matrix", ("systems", "workflow", "totals", "duplicate_rate_upper_95")),
        ("fault_matrix", ("systems", "workflow", "totals", "by_group", "single", "runs")),
    ],
)
def test_a_changed_number_in_a_report_fails_the_gate(
    copy: results.Area, name: str, at: tuple[str | int, ...]
) -> None:
    change(copy, name, at, 7)
    assert gate.check(copy).differences


def test_the_gate_names_the_reports_that_do_not_exist(tmp_path: Path) -> None:
    checked = gate.check(area_in(tmp_path))
    assert checked.differences == []
    assert set(checked.not_run) == set(gate.ANALYSES)


def test_the_gate_fails_on_a_report_without_its_rows(copy: results.Area) -> None:
    (copy.runs / "test.jsonl.gz").unlink()
    assert any("test.jsonl.gz is missing" in d for d in gate.check(copy).differences)
