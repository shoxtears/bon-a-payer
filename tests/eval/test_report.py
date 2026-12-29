"""The report and the gate on hand made rows, written by the commands that write the real
ones.
"""

import json
import shutil
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import JsonValue, TypeAdapter

from bap.contracts import CheckName, CheckResult, CheckStatus, FileFormat
from bap.eval import confirm, corpus, data, figures, freeze, gate, orders, redteam, report, results
from bap.eval.baselines import Answered
from bap.eval.fields import Outcome
from bap.eval.judge import Scored
from bap.redteam import Channel, Component, Family, Goal
from bap.risk.calibrate import THRESHOLDS
from chaos import report as chaos_report
from chaos import runner
from chaos.matrix import BEHAVIOURS, RIVALS, Group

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
    source: dict[str, object] = {"git_commit": "a" * 40, "uncommitted": []}
    body = chaos_report.build(lines, jobs, {}, 1, "code", source, runner.Measured())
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


# --- The report --------------------------------------------------------------------------------

PAGE = Path("docs/EVALUATION.md")


def templates(folder: Path) -> None:
    (folder / "docs").mkdir(exist_ok=True)
    blocks = "".join(
        f"<!-- generated:{n} -->\n<!-- /generated:{n} -->\n"
        for n in ("opening-a", "opening-b", "failures", "results", "operations")
    )
    (folder / "README.md").write_text(f"# R\n\n{blocks}")
    (folder / "docs/CASE.md").write_text(
        "<!-- generated:case-results -->\n<!-- /generated:case-results -->\n"
    )


@pytest.fixture
def written(copy: results.Area, tmp_path: Path) -> results.Area:
    templates(tmp_path)
    return copy


def stored[T: results.Report](area: results.Area, name: str, model: type[T]) -> T:
    return model.model_validate_json((area.reports / f"{name}.json").read_bytes())


def line_of(text: str, start: str) -> str:
    return next(line for line in text.splitlines() if line.startswith(start))


def test_report_matches_json(written: results.Area, tmp_path: Path) -> None:
    files = report.build(written, tmp_path)
    text = files[PAGE]
    h1 = stored(written, "h1", confirm.H1).stops[0]
    assert h1.risk_upper is not None
    row_h1 = line_of(text, "| H1 ")
    assert f"{h1.wrong} of {h1.approvals} wrong" in row_h1
    assert f"{report.percent(h1.straight_through)} through" in row_h1
    assert f"wrong at most {report.at_most(h1.risk_upper)}" in row_h1
    h2 = stored(written, "h2", confirm.H2).comparison
    assert f"(a) {h2.as_is['a'].wrong}, (b) {h2.as_is['b'].wrong}" in line_of(text, "| H2 ")
    h7 = stored(written, "h7", confirm.H7).test
    assert f"agent {h7.agent_exact}, set search {h7.opponent_exact} of 40" in text
    h5 = json.loads((written.reports / "fault_matrix.json").read_text())["systems"]["workflow"]
    assert f"in {h5['totals']['struck']} struck runs" in line_of(text, "| H5 ")
    assert line_of(text, "| H1 ") in files[Path("README.md")]
    assert f"{h1.wrong} of {h1.approvals}, at most" in files[Path("docs/CASE.md")]
    assert "Rehearsal on dev, not evidence" in text
    assert all(
        "Rehearsal on dev, not evidence" in t for p, t in files.items() if p.suffix == ".svg"
    )


def test_a_missing_report_is_shown_as_not_run(written: results.Area, tmp_path: Path) -> None:
    (written.reports / "h1.json").unlink()
    (written.reports / "fault_matrix.json").unlink()
    files = report.build(written, tmp_path)
    text = files[PAGE]
    assert line_of(text, "| H1 ").count("not run") == 3
    assert line_of(text, "| H5 ").count("not run") == 3
    assert "## H1. Half of the invoices go through alone (version 1)\n\nNot run." in text
    assert Path("docs/media/through.svg") not in files


def test_an_older_fault_matrix_is_not_shown_as_a_result(
    written: results.Area, tmp_path: Path
) -> None:
    old = {"git_commit": "b" * 40, "systems": {"workflow": {"totals": {"runs": 3}}}}
    (written.reports / "fault_matrix.json").write_text(json.dumps(old))
    text = report.build(written, tmp_path)[PAGE]
    assert "The file of commit bbbbbbb is of an older form." in text


def test_check_finds_an_edited_page_and_a_figure_without_data(
    written: results.Area, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    files = report.build(written, tmp_path)
    report.write(files, out)
    assert report.stale(files, out) == []
    (out / PAGE).write_text("edited")
    assert report.stale(files, out) == [PAGE]
    (written.reports / "problems.json").unlink()
    fewer = report.build(written, tmp_path)
    assert Path("docs/media/missed.svg") in report.stale(fewer, out)


def test_a_rehearsal_report_is_refused_as_evidence(written: results.Area, tmp_path: Path) -> None:
    real = results.Area(written.reports, written.runs, rehearsal=False)
    with pytest.raises(freeze.Refused, match="wrong place"):
        report.build(real, tmp_path)


def test_figures_are_the_same_bytes_for_the_same_input(
    written: results.Area, tmp_path: Path
) -> None:
    def drawn() -> dict[Path, str]:
        return {p: t for p, t in report.build(written, tmp_path).items() if p.suffix == ".svg"}

    first = drawn()
    assert {p.stem for p in first} == {"approved", "booked_twice", "through", "missed", "matrix"}
    assert drawn() == first
    for svg in first.values():
        assert "<script" not in svg
        assert "prefers-color-scheme:dark" in svg


def test_the_cost_figure_names_the_models_by_their_numbers() -> None:
    readings = [
        figures.Reading("claude-haiku-5-5", "llm-text", 100, 0.9, 0.02, 0.3),
        figures.Reading("claude-opus-5-6", "llm-text", 100, 0.95, 0.02, 12.0),
    ]
    assert figures.cost_quality(readings).title == (
        "Opus reads 95% of invoices right against 90% for Haiku, at 40 times the cost"
    )


# --- Sentences ----------------------------------------------------------------------------------


def matrix_of(area: results.Area, **totals: int) -> report.Matrix:
    matrix = report.Matrix.model_validate_json((area.reports / "fault_matrix.json").read_bytes())
    ours = matrix.systems["workflow"]
    changed = ours.model_copy(update={"totals": ours.totals.model_copy(update=totals)})
    return matrix.model_copy(update={"systems": {"workflow": changed}})


def without_threshold(h1: confirm.H1) -> confirm.H1:
    stop = h1.stops[0].model_copy(update={"threshold": None, "approvals": 0, "straight_through": 0})
    return h1.model_copy(update={"stops": (stop,), "verdict": "insufficient evidence"})


def test_no_threshold_is_reported_as_insufficient_evidence(copy: results.Area) -> None:
    h1 = without_threshold(stored(copy, "h1", confirm.H1))
    h2 = stored(copy, "h2", confirm.H2).model_copy(update={"verdict": "insufficient evidence"})
    h3 = stored(copy, "h3", confirm.H3)
    h6 = stored(copy, "h6", confirm.H6)
    h7 = stored(copy, "h7", confirm.H7).model_copy(update={"verdict": "insufficient evidence"})
    short = matrix_of(copy).model_copy(update={"runs_wanted": 9})
    for sentence in (
        report.h1_sentence(h1),
        report.h2_sentence(h2),
        report.h3_errors_sentence(h3),
        report.h3_clean_sentence(h3.model_copy(update={"flags_verdict": "insufficient evidence"})),
        report.h5_sentence(short, None),
        report.h6_sentence(h6),
        report.h7_sentence(h7),
    ):
        assert sentence.startswith("Insufficient evidence")
    assert "no invoice is approved without a person" in report.claim(h1, short)
    assert "No threshold was certified" in figures.through_vs_wrong(h1, None).title
    assert "no automatic approval" in report.cv_share(h1, None)[0]


def not_supported(area: results.Area) -> dict[str, tuple[str, str]]:
    """By hypothesis, the sentence when it holds and when it does not."""
    h1 = stored(area, "h1", confirm.H1)
    stop = h1.stops[0]
    weak = stop.model_copy(update={"straight_through_lower": 0.4, "risk_upper": 0.02})
    failed = h1.model_copy(update={"stops": (weak,), "verdict": "not supported"})
    h2 = stored(area, "h2", confirm.H2)
    h3 = stored(area, "h3", confirm.H3)
    h6 = stored(area, "h6", confirm.H6)
    flipped = h6.thresholds[0].model_copy(
        update={
            "verdict": "not supported",
            "all": confirm.Flips(triples=200, flips=1, upper=0.03, changed=1),
        }
    )
    held = h6.thresholds[0].model_copy(
        update={
            "verdict": "supported",
            "all": confirm.Flips(triples=200, flips=0, upper=0.015, changed=0),
        }
    )
    h7 = stored(area, "h7", confirm.H7)

    def both[T: results.Report](
        sentence: Callable[[T], str], of: T, verdict: str
    ) -> tuple[str, str]:
        yes, no = (
            sentence(of.model_copy(update={verdict: v})) for v in ("supported", "not supported")
        )
        return yes, no

    return {
        "H1": (report.h1_sentence(h1), report.h1_sentence(failed)),
        "H2": both(report.h2_sentence, h2, "verdict"),
        "H3 errors": both(report.h3_errors_sentence, h3, "errors_verdict"),
        "H3 clean": both(report.h3_clean_sentence, h3, "flags_verdict"),
        "H5": (
            report.h5_sentence(matrix_of(area), None),
            report.h5_sentence(matrix_of(area, doubled=1, duplicate=1), None),
        ),
        "H6": (
            report.h6_sentence(h6.model_copy(update={"thresholds": (held,)})),
            report.h6_sentence(h6.model_copy(update={"thresholds": (flipped,)})),
        ),
        "H7": both(report.h7_sentence, h7, "verdict"),
    }


def test_not_supported_is_said_as_plainly_as_supported(copy: results.Area) -> None:
    for name, (yes, no) in not_supported(copy).items():
        assert yes.startswith("Supported"), name
        assert no.startswith("Not supported"), name
    h1 = stored(copy, "h1", confirm.H1)
    weak = h1.stops[0].model_copy(update={"straight_through_lower": 0.4})
    failed = h1.model_copy(update={"stops": (weak,), "verdict": "not supported"})
    assert "was not met" in report.claim(failed, matrix_of(copy, doubled=2))
    assert "booked 2 twice" in report.claim(failed, matrix_of(copy, doubled=2))
    assert "short of half" in figures.through_vs_wrong(failed, None).title
    assert "2 of 2 fault runs booked twice" in report.cv_faults(matrix_of(copy, doubled=2))[1]


def test_the_cv_line_keeps_its_length(copy: results.Area) -> None:
    second_version(copy)
    found = report.read(copy, Path())
    assert found.h1 is not None
    for share in (None, found.h1, without_threshold(found.h1)):
        for matrix in (None, matrix_of(copy), matrix_of(copy, doubled=1200, struck=2700)):
            for versions in (None, found.versions):
                made = replace(found, h1=share, matrix=matrix, versions=versions)
                points, line = report.cv_lines(made)
                assert len(points) == 3
                assert len(line.split()) <= 20, line


def test_three_quarters_is_said_only_where_every_version_is_near_it() -> None:
    assert report.in_words(0.766, 0.746) == "about three quarters"
    assert report.in_words(0.766, 0.61) == "76.6%"
    assert report.in_words(0.8) == "80.0%"


# --- Error analysis -----------------------------------------------------------------------------


def test_the_cause_of_a_hold_comes_from_the_row() -> None:
    held = row(1, hold=True)
    assert report.cause(held, 0, approved=False) == "matching"
    seen = results.ErrorSeen(outcome="wrong", caught=False)
    priced = held.model_copy(
        update={
            "errors": {"lines.0.unit_price": seen},
            "checks": tuple(
                c.model_copy(update={"fields": ("lines.0.unit_price",)}) for c in held.checks
            ),
        }
    )
    assert report.cause(priced, 0, approved=False) == "reading"
    assert report.cause(priced, 0, approved=True) == "reading"
    waiting = row(2).model_copy(
        update={
            "checks": tuple(
                c.model_copy(update={"status": CheckStatus.MISSING})
                if c.name is CheckName.XML_MATCHES_PAGE
                else c
                for c in row(2).checks
            )
        }
    )
    assert report.cause(waiting, 0, approved=False) == "policy"
    assert report.cause(row(3), 0, approved=False) == "unclear"


# --- Version 2 ----------------------------------------------------------------------------------


def invented(approvals: int, invoices: int, *, wrong: int = 0) -> confirm.Approved:
    """Figures that are clearly made up: the real reports of version 2 are not read here."""
    return confirm.Approved(
        threshold=1,
        invoices=invoices,
        approvals=approvals,
        share=approvals / invoices,
        lower=0.001,
        upper=0.077,
        wrong=wrong,
        risk_upper=0.088,
        euros_approved=Decimal("1111.11"),
        euros_wrong=Decimal("22.22"),
    )


def second_version(area: results.Area, *, verdict: confirm.Verdict = "not supported") -> None:
    two = report.second_of(area)
    run = confirm.header(two, {})
    calibration = stored(area, "calibration", confirm.Calibration)
    reports: dict[str, results.Report] = {
        "calibration": calibration.model_copy(update={"run": run, "evidence": "rerun"}),
        "h8": confirm.H8(
            run=run,
            evidence="new",
            all=invented(13, 500, wrong=13),
            by_kind={f"kind_{n}": invented(n, 100, wrong=n) for n in (1, 2, 3, 4, 5)},
            verdict=verdict,
        ),
        "unusual": confirm.Unusual(
            run=run,
            evidence="new",
            found=invented(217, 300),
            held_by_check={"document_type failed": 71, "price missing": 12},
        ),
        "versions": confirm.Versions(
            run=run,
            sets={
                name: confirm.Compared(
                    evidence=evidence,
                    version_1=invented(411, 500, wrong=333),
                    version_2=invented(377, 500, wrong=3),
                )
                for name, evidence in confirm.COMPARED.items()
            },
            changed_on_test=confirm.Changed(
                newly_held=34,
                newly_held_by_check={"document_type failed": 34},
                newly_held_by_format={"pdf": 34},
                newly_approved=(),
            ),
        ),
    }
    for name, made in reports.items():
        results.write_report(two, name, made)


def block(text: str, name: str) -> str:
    return text.split(f"<!-- generated:{name} -->")[1].split(f"<!-- /generated:{name} -->")[0]


def test_version_2_stands_beside_version_1(written: results.Area, tmp_path: Path) -> None:
    second_version(written)
    files = report.build(written, tmp_path)
    text, readme = files[PAGE], files[Path("README.md")]
    section = text.split("## Version 2\n")[1].split("\n## ")[0]
    assert "Not supported. Version 2 approved 13 of 500 documents" in section
    assert "| kind 2 | 2 of 100 |" in section
    assert "document_type failed | 71" in section
    assert "| test | rerun |" in section
    assert "| unseen-kinds | new |" in section
    assert "34 invoices that version 1 approved are now held" in section
    for name, table_of in (("README", readme), ("page", text)):
        assert line_of(table_of, "| H8 ").endswith("| not supported |"), name
    assert "| H8. Documents of unseen kinds approved | 2 | 13 of 500" in files[Path("docs/CASE.md")]
    first = block(readme, "opening-a")
    assert "and version 2, which the demo runs, 377 (75.4%, 3 wrong)" in first
    assert "by version 1, 0 wrong.**" in first
    assert "a second look at the same set" in first
    failures = block(readme, "failures")
    new = line_of(failures, "| 500 documents of five new kinds, unknown to both versions")
    assert new.endswith("| none | 411 | 13 |")
    usual = line_of(failures, "| 500 ordinary invoices with unusual wording")
    assert usual.endswith("| all | 411, 333 wrong | 377, 3 wrong |")
    assert "it missed its own bar of 5%" in failures
    cv = files[Path("reports/cv.md")]
    assert "five new kinds: 3% still got through, against 82% with the first version." in cv
    assert "377" in files[Path("docs/media/approved.svg")]


def test_without_version_2_every_place_says_not_run(written: results.Area, tmp_path: Path) -> None:
    files = report.build(written, tmp_path)
    assert line_of(files[PAGE], "| H8 ").count("not run") == 3
    section = files[PAGE].split("## Version 2\n")[1].split("\n## ")[0]
    assert section.count("Not run.") >= 4
    assert "Version 2 on the same invoices: not run." in files[Path("README.md")]
    assert "not run" in files[Path("docs/media/approved.svg")]


def test_the_count_of_the_held_out_kinds_comes_from_the_rows(
    written: results.Area, tmp_path: Path
) -> None:
    found = rows(1, 10, held=4)
    results.write_rows(written.runs / "shift-heldout.jsonl.gz", found)
    # the four with a problem tag are held by their failed check, so none of them was approved
    readme = report.build(written, tmp_path)[Path("README.md")]
    old = line_of(readme, "| 4 price above order, known when version 2 was written")
    assert old.endswith("| none | 0 | not run |")


def test_check_counts_the_held_out_kinds_again_from_the_rows(
    written: results.Area, tmp_path: Path
) -> None:
    path = written.runs / "shift-heldout.jsonl.gz"
    results.write_rows(path, rows(1, 10, held=4))
    out = tmp_path / "out"
    report.write(report.build(written, tmp_path), out)
    results.write_rows(path, rows(1, 10, held=3))
    assert Path("README.md") in report.stale(report.build(written, tmp_path), out)


def test_the_second_figure_of_the_opening_names_the_programs_in_plain_words(
    written: results.Area, tmp_path: Path
) -> None:
    matrix = matrix_of(written, struck=900, unresolved=40, held=20, posted_once=840)
    retry = matrix.systems["workflow"]
    loops = {
        "naive retry": retry.model_copy(
            update={"totals": retry.totals.model_copy(update={"doubled": 111, "posted_once": 729})}
        ),
    }
    matrix = matrix.model_copy(update={"systems": {**matrix.systems, **loops}})
    (written.reports / "fault_matrix.json").write_text(matrix.model_dump_json())
    files = report.build(written, tmp_path)
    second = block(files[Path("README.md")], "opening-b")
    assert "| No answer, so send it again | 111 of 900 | 0 of 0 |" in second
    assert (
        "The price: 60 of these 900 runs ended with a person, 40 with a question and 20 held."
        in second
    )
    svg = files[Path("docs/media/booked_twice.svg")]
    assert "Booked twice: 111 of 900" in svg
    assert set(report.NO_ANSWER) < set(BEHAVIOURS)
    assert set(report.RIVALS) == set(RIVALS)
    assert "Ended with a person: 60" in svg


def test_lost_answers_and_rival_invoices_are_counted_apart_from_the_other_faults(
    written: results.Area,
) -> None:
    cells = [
        report.CellRow(cell="single/a/lost_response", struck=4, doubled=3),
        report.CellRow(cell="pair/b/late_beyond", struck=6, doubled=1),
        report.CellRow(cell="single/a/sigkill", struck=5, doubled=5),
        report.CellRow(cell="single/a/rival_total", struck=8, held=7),
        report.CellRow(cell="single/a/rejection", struck=2, held=2),
    ]
    matrix = matrix_of(written, struck=25, doubled=9, held=9, unresolved=0, posted_once=7)
    ours = matrix.systems["workflow"].model_copy(update={"cells": cells})
    matrix = matrix.model_copy(update={"systems": {"workflow": ours}})
    text = report.opening_b(replace(report.read(written, Path()), matrix=matrix), {})
    assert line_of(text, "| Bon à payer").endswith("| 9 of 25 | 4 of 10 |")
    assert "In 7 of the held ones a second invoice claimed the same goods" in text


def test_version_2_without_a_threshold_is_said_to_approve_nothing(
    written: results.Area, tmp_path: Path
) -> None:
    second_version(written, verdict="insufficient evidence")
    two = report.second_of(written)
    versions = stored(two, "versions", confirm.Versions)
    none = invented(0, 500).model_copy(update={"threshold": None})
    sets = {
        name: compared.model_copy(update={"version_2": none})
        for name, compared in versions.sets.items()
    }
    results.write_report(two, "versions", versions.model_copy(update={"sets": sets}))
    files = report.build(written, tmp_path)
    assert "so it approves nothing alone" in block(files[Path("README.md")], "failures")
    assert "certified no automatic approval." in files[Path("reports/cv.md")]
    assert "No threshold was certified" in files[Path("docs/media/approved.svg")]


def worded(number: int, tag: str, file_format: FileFormat, *, hold: bool) -> results.InvoiceRow:
    made = row(number, hold=hold, loss=True)
    return made.model_copy(update={"tags": (tag,), "file_format": file_format})


def unseen_rows(area: results.Area, *, held: set[int], version: int) -> None:
    """Pro formas and void documents: a title, a type code or only a sentence names them."""
    made = [
        worded(1, "wording:pro_forma:0", FileFormat.PDF, hold=1 in held),
        worded(2, "wording:pro_forma:0", FileFormat.UBL, hold=2 in held),
        worded(3, "wording:void_document:0", FileFormat.UBL, hold=3 in held),
        worded(4, "wording:void_document:0", FileFormat.FACTURX, hold=4 in held),
    ]
    two = report.second_of(area)
    folder = two.runs if version == 2 else two.runs.parent / "v1"
    results.write_rows(folder / "unseen-kinds.jsonl.gz", made)


def test_the_unseen_kinds_are_split_by_where_they_name_their_kind(
    written: results.Area, tmp_path: Path
) -> None:
    second_version(written)
    unseen_rows(written, held=set(), version=1)
    unseen_rows(written, held={1, 2, 4}, version=2)
    files = report.build(written, tmp_path)
    text = files[PAGE]
    assert "This split was made after the result was seen." in text
    # a title on a PDF, a code in UBL and a stamp on Factur-X name it; UBL has no stamp
    named = line_of(text, "| In a title or a stamp")
    assert named.endswith("| 3 | 3 | 0 |")
    assert line_of(text, "| In none of these").endswith("| 1 | 1 | 1 |")
    assert "It was zero on 0 of the 1 documents" in text
    failures = block(files[Path("README.md")], "failures")
    assert "names the kind, 0 of 3 got through." in failures
    assert "Where none of these does, 1 of 1 did:" in failures


def test_the_opening_follows_the_verdict_on_h8(written: results.Area, tmp_path: Path) -> None:
    second_version(written, verdict="supported")
    failures = block(report.build(written, tmp_path)[Path("README.md")], "failures")
    assert "On the new ones it met its own bar of 5%." in failures
    assert "missed" not in failures


def test_the_wrong_approval_of_version_1_on_unusual_wording_is_told(
    written: results.Area, tmp_path: Path
) -> None:
    second_version(written)
    seen = results.ErrorSeen(outcome="wrong", caught=True)
    wrong = row(1, loss=True).model_copy(
        update={"errors": {"issue_date": seen}, "file_format": FileFormat.SCAN}
    )
    two = report.second_of(written)
    results.write_rows(two.runs.parent / "v1" / "unusual-wording.jsonl.gz", [wrong, row(2)])
    text = report.build(written, tmp_path)[PAGE]
    assert "One was a wrong issue date on a scan, which the verifier had caught, 10.00 EUR." in text


def test_the_old_kinds_never_stand_without_the_new_ones(
    written: results.Area, tmp_path: Path
) -> None:
    second_version(written)
    found = rows(1, 10, held=4)
    two = report.second_of(written)
    results.write_rows(written.runs / "shift-heldout.jsonl.gz", found)
    results.write_rows(two.runs / "shift-heldout.jsonl.gz", found)
    files = report.build(written, tmp_path)
    for text in (
        block(files[Path("README.md")], "failures"),
        block(files[Path("docs/CASE.md")], "case-results"),
    ):
        old = line_of(text, "| 4 price above order, known when version 2 was written")
        assert old.endswith("| none | 0 | 0 |")
        assert line_of(text, "| 500 documents of five new kinds").endswith("| 411 | 13 |")
        assert report.BOUND_HOLDS in text
    assert "(#where-it-fails)" in block(files[Path("README.md")], "opening-a")


# --- Capacity and containment -------------------------------------------------------------------


def measurements(
    folder: Path, *, outside: int = 0, second_run: dict[str, int] | None = None
) -> None:
    """Small made-up files of ``ops/capacity``."""
    level = {
        "runs": 2,
        "per_minute": 39.9,
        "p50_s": 1.0,
        "p95_s": 2.01,
        "pdf_lock_busy_share": 0.5,
        "pdf_lock_held_s_by_step": {"extract": 6.0, "verify": 4.0},
        "peak_memory_mib": {"worker": 1000.0},
    }
    ended = {"awaiting_review": 3, "posted": 7}
    capacity = {
        "machine": {"cpu": "Made-up CPU", "cores": 4, "memory": "8 GB"},
        "note": "Model time is left out. These ten are not a random sample.",
        "commit": "abc1234",
        "invoices_per_run": 10,
        "files_per_run": {"pdf": 8, "xml": 2},
        "model_time": {"a": {"calls": 3, "mean_s": 1.0}, "b": {"calls": 1, "mean_s": 3.0}},
        "summary": {
            "levels": {"4": level, "8": level | {"per_minute": 41.0}},
            "gain_of_8_over_4": 0.028,
            "recommended_parallel": 4,
        },
        "runs": [
            {"start": {"at": "2030-01-02T03:00:00+00:00"}, "ended_as": how}
            for how in (ended, second_run or ended)
        ],
    }
    cancels = [
        {"during": "model request", "requests_after": 0},
        {"during": "tool loop", "requests_after": 9},
    ]
    total = {
        "runs": 1234,
        "tool_calls": 5000,
        "calls_outside_the_three": outside,
        "runs_that_note_refusals": 1000,
        "tool_calls_in_those": 4000,
        "refused_reads": 0,
    }
    containment = {
        "limit": "Containment was measured on one system only.",
        "recorded_runs": {"source": "made/up", "total": total},
        "trials_without_a_model": {
            "reads_of_another_supplier": {"attempts": 3, "refused": 3, "noted": 3},
            "shell": {"asked_for": 1, "ran": 0},
            "cancellations": {
                "trials": 2,
                "processes_before": 6,
                "processes_after_5_s": 6,
                "processes_at_the_end": 0,
                "requests_after": 9,
                "last_request_after_s": 4.5,
                "runs": cancels,
            },
        },
    }
    (folder / "reports").mkdir(exist_ok=True)
    (folder / "reports/capacity.json").write_text(json.dumps(capacity))
    (folder / "reports/containment.json").write_text(json.dumps(containment))


def test_the_readme_says_capacity_and_containment_from_the_files(
    written: results.Area, tmp_path: Path
) -> None:
    measurements(tmp_path)
    files = report.build(written, tmp_path)
    lines = block(files[Path("README.md")], "operations")
    # mean call (3 * 1 + 1 * 3) / 4 = 1.5 s, lock 10 s over 10 invoices: 60 / 2.5 = 24
    assert "one worker takes 39 invoices a minute with 4 uploads at a time" in lines
    assert "at 1.5 s for a model call it would take about 24 a minute: an estimate" in lines
    assert "called none but its three tools in 1,234 recorded runs" in lines
    page = files[PAGE]
    assert "| 4 | 39 | 1.0 s | 2.1 s | 50.0% | 1,000 MiB |" in page
    assert "That is under the 15% that were asked for, so the level to use is 4." in page
    assert "ended the same way: 3 held for a person and 7 posted." in page
    assert "These ten are not a random sample." in page
    assert "0 in 1 trial cancelled during a model request and 9 in 1 trial" in page


def test_a_call_outside_the_three_tools_is_said(written: results.Area, tmp_path: Path) -> None:
    measurements(tmp_path, outside=2)
    lines = block(report.build(written, tmp_path)[Path("README.md")], "operations")
    assert "made 2 calls outside its three tools in 1,234 recorded runs" in lines
    assert "none but" not in lines


def test_runs_that_ended_differently_are_not_said_to_be_alike(
    written: results.Area, tmp_path: Path
) -> None:
    measurements(tmp_path, second_run={"posted": 10})
    page = report.build(written, tmp_path)[PAGE]
    assert "The 2 runs did not all end the same way" in page
    assert "ended the same way:" not in page


def test_without_the_measurements_the_places_say_not_run(
    written: results.Area, tmp_path: Path
) -> None:
    files = report.build(written, tmp_path)
    lines = block(files[Path("README.md")], "operations")
    assert "Capacity: not run" in lines
    assert "Containment of the order agent: not run" in lines
    assert "## Capacity\n\nNot run." in files[PAGE]
    assert "## Containment of the order agent\n\nNot run." in files[PAGE]
