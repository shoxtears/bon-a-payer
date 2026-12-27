"""``python -m bap.eval.binding``: what the verifier says about recorded readings of dev.

No model is called: the readings come from ``runs/``. The bars are judged on the chosen
configuration, ``llm-text`` for files with a text layer and ``llm-vision`` for scans. The other
runs only add real errors.
"""

import argparse
import gzip
import json
import re
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import cache
from pathlib import Path

from pydantic import JsonValue, TypeAdapter

from bap.contracts import BindingStatus, Field, FieldBinding, FileFormat, History, InvoiceDoc, Model
from bap.eval import data, fields
from bap.eval.arms import ARMS, cached_words
from bap.read.page import Page
from bap.verify import verify

RUNS = Path("runs")
REPORT = Path("reports/binding.json")
# By the position of the invoice in dev. Most rules were tuned on the first range only, the last
# three after a look at the errors of all of dev: only the closed sets give an honest figure.
RANGES = {"0..499": range(500), "500..799": range(500, 800), "800..999": range(800, 1000)}
MODEL = "claude-haiku-5-5"
BARS = {"errors_caught": 0.8, "clean_flagged": 0.05}
# The extraction runs of dev. Other files in ``runs/`` hold other things than readings.
_RUN = re.compile(
    rf"(?:dev-final|dev500|best500|dev-0-32)-(?:{'|'.join(map(re.escape, ARMS))})\b.*"
)
_WRONG = (fields.Outcome.WRONG, fields.Outcome.MISSED, fields.Outcome.INVENTED)


class _Row(Model, extra="ignore"):
    seed: int
    doc: dict[str, JsonValue]


_ROW = TypeAdapter(_Row)
_JSON: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)


@dataclass(frozen=True)
class Invoice:
    position: int
    history: History
    words: tuple[Page, ...]


def invoices(positions: range) -> dict[int, Invoice]:
    """The invoices of dev with a page, by seed."""
    found: dict[int, Invoice] = {}
    for position, item in enumerate(data.dataset("dev")):
        if position >= positions.stop:
            break
        history = item.history
        if position >= positions.start and history.page is not None:
            found[history.seed] = Invoice(position, history, cached_words(item.content))
    return found


def readings(path: Path) -> Iterator[tuple[int, InvoiceDoc]]:
    with gzip.open(path, "rt", encoding="utf-8") as lines:
        for line in lines:
            row = _ROW.validate_json(line)
            yield row.seed, InvoiceDoc.model_validate_json(json.dumps(row.doc))


def runs(folder: Path = RUNS) -> tuple[dict[str, dict[int, InvoiceDoc]], list[str]]:
    """The readings of every run on dev, and the runs that make up the chosen configuration.

    The final runs cover all of dev. Until they exist, the two earlier ranges stand in.
    """
    names = [f"dev-final-{arm}-{MODEL}" for arm in ("llm-text", "llm-vision")]
    if not all((folder / f"{name}.jsonl.gz").exists() for name in names):
        names = [
            f"{stem}-{arm}-{MODEL}"
            for stem in ("dev500", "best500")
            for arm in ("llm-text", "llm-vision")
        ]
    paths = {p.name.removesuffix(".jsonl.gz"): p for p in sorted(folder.glob("*.jsonl.gz"))}
    found = {name: dict(readings(p)) for name, p in paths.items() if _RUN.fullmatch(name)}
    return found, [name for name in names if name in found]


def relevant(path: str, gold: InvoiceDoc) -> bool:
    """As in ``fields``: line units and labels are read by no check, and a line description
    only when the line has no article code."""
    parts = path.split(".")
    if parts[0] == "adjustments":
        return parts[-1] != "label"
    if parts[0] != "lines":
        return True
    index = int(parts[1])
    if parts[2] == "description":
        return index < len(gold.lines) and gold.lines[index].article.value is None
    return parts[2] != "unit"


def errors(gold: InvoiceDoc, doc: InvoiceDoc) -> dict[str, fields.Outcome]:
    scored = fields.score(gold, doc).fields
    return {p: o for p, o in scored.items() if o in _WRONG and relevant(p, gold)}


def flags(bindings: Sequence[FieldBinding]) -> dict[str, BindingStatus]:
    return {b.path: b.status for b in bindings if b.status is not BindingStatus.OK}


def caught(path: str, doc: InvoiceDoc, flagged: dict[str, BindingStatus]) -> bool:
    """Whether a binding that disputes the value of ``path`` is among the flags.

    The scoring names accounts and order numbers by their value, the verifier by their place.
    """
    name, _, value = path.partition(".")
    if name not in ("ibans", "order_references"):
        return path in flagged
    listed: tuple[Field[str], ...] = getattr(doc, name)
    for i, field in enumerate(listed):
        if field.value == value:
            return f"{name}.{i}" in flagged
    return any(p.startswith(f"{name}.") for p in flagged)


@dataclass(frozen=True)
class Judged:
    position: int
    scan: bool
    seed: int
    doc: InvoiceDoc
    wrong: dict[str, fields.Outcome]
    flagged: dict[str, BindingStatus]


def judge(invoice: Invoice, doc: InvoiceDoc) -> Judged:
    history = invoice.history
    assert history.page is not None
    bindings = verify(doc, invoice.words, history.xml, history.records)
    return Judged(
        invoice.position,
        history.file_format is FileFormat.SCAN,
        history.seed,
        doc,
        errors(history.page, doc),
        flags(bindings),
    )


def _share(hits: int, total: int) -> dict[str, float | int]:
    return {"hits": hits, "total": total, "share": round(hits / total, 4) if total else 0.0}


def disputed(item: Judged) -> Judged:
    """``item`` with only the flags that fail the binding check: ``not_found`` only misses."""
    flagged = {p: s for p, s in item.flagged.items() if s is not BindingStatus.NOT_FOUND}
    return replace(item, flagged=flagged)


def _bars(judged: Sequence[Judged]) -> dict[str, dict[str, float | int]]:
    hits = [caught(p, j.doc, j.flagged) for j in judged for p in j.wrong]
    clean = [j for j in judged if not j.wrong]
    return {
        "errors_caught": _share(sum(hits), len(hits)),
        "clean_flagged": _share(sum(bool(j.flagged) for j in clean), len(clean)),
    }


def figures(judged: Sequence[Judged]) -> dict[str, object]:
    by_kind: dict[str, list[bool]] = {}
    by_field: dict[str, list[bool]] = {}
    for item in judged:
        for path, outcome in item.wrong.items():
            hit = caught(path, item.doc, item.flagged)
            by_kind.setdefault(str(outcome), []).append(hit)
            by_field.setdefault(fields.field_name(path), []).append(hit)
    noisy = [item for item in judged if not item.wrong and item.flagged]
    return {
        "invoices": len(judged),
        **_bars(judged),
        "disputed_only": _bars([disputed(item) for item in judged]),
        "by_kind": {k: _share(sum(v), len(v)) for k, v in sorted(by_kind.items())},
        "by_field": {k: _share(sum(v), len(v)) for k, v in sorted(by_field.items())},
        "flags_on_clean": dict(
            Counter(
                f"{fields.field_name(p)} {s}" for item in noisy for p, s in item.flagged.items()
            ).most_common(20)
        ),
    }


# --- Injected swaps ----------------------------------------------------------------------------

_DATE = re.compile(r"\b(\d{2})[./](\d{2})[./](\d{4}|\d{2})\b")
_DELIVERY = re.compile(r"\bBL\d{4,}\b")


def _node(tree: JsonValue, path: str) -> JsonValue:
    """What stands at a dotted path of a dumped reading, or None."""
    for part in path.split("."):
        if isinstance(tree, list) and int(part) < len(tree):
            tree = tree[int(part)]
        elif isinstance(tree, dict):
            tree = tree.get(part)
        else:
            return None
    return tree


def _put(doc: InvoiceDoc, changes: dict[str, object]) -> InvoiceDoc:
    """``doc`` with other values at these dotted paths."""
    tree = _JSON.validate_json(doc.model_dump_json())
    for path, value in changes.items():
        field = _node(tree, path)
        assert isinstance(field, dict)
        field["value"] = str(value)
    return InvoiceDoc.model_validate_json(json.dumps(tree))


def _get(doc: InvoiceDoc, path: str) -> JsonValue:
    return _node(_JSON.validate_json(doc.model_dump_json()), f"{path}.value")


PAIRS = {
    "net and gross total": ("total_net", "total_gross"),
    "VAT and gross total": ("total_vat", "total_gross"),
    "supplier and buyer SIREN": ("supplier.siren", "buyer.siren"),
    "supplier and buyer VAT number": ("supplier.vat_id", "buyer.vat_id"),
    "supplier and buyer name": ("supplier.name", "buyer.name"),
    "unit price and net amount of a line": ("lines.0.unit_price", "lines.0.net"),
    "quantity and unit price of a line": ("lines.0.quantity", "lines.0.unit_price"),
    "net amounts of two lines": ("lines.0.net", "lines.1.net"),
    "quantities of two lines": ("lines.0.quantity", "lines.1.quantity"),
    "article codes of two lines": ("lines.0.article", "lines.1.article"),
    "base and tax of a VAT row": ("vat_table.0.base", "vat_table.0.tax"),
}


def swaps(doc: InvoiceDoc, words: tuple[Page, ...]) -> Iterator[tuple[str, InvoiceDoc, list[str]]]:
    """Plausible mistakes made on purpose: name, changed reading and the paths that are wrong."""
    for name, (first, second) in PAIRS.items():
        a, b = _get(doc, first), _get(doc, second)
        if a is not None and b is not None and a != b:
            yield name, _put(doc, {first: b, second: a}), [first, second]
    text = " ".join(w.text for page in words for line in page.lines for w in line)
    note = _DELIVERY.search(text)
    if note and doc.number.value and note[0] != doc.number.value:
        yield "delivery note as number", _put(doc, {"number": note[0]}), ["number"]
    if issued := doc.issue_date.value:
        for match in _DATE.finditer(text):
            day, month, year = (int(part) for part in match.groups())
            other = issued.replace(year=year + 2000 if year < 100 else year, month=month, day=day)
            if other != issued:
                yield "another date as issue date", _put(doc, {"issue_date": other}), ["issue_date"]
                break
    net, gross = doc.total_net.value, doc.total_gross.value
    if net is not None and gross is not None and net != gross and doc.lines:
        first = doc.lines[0].net.value
        if first is not None and first not in (net, Decimal(0)):
            yield "a line amount as net total", _put(doc, {"total_net": first}), ["total_net"]


def injected(items: Sequence[tuple[Invoice, InvoiceDoc]]) -> dict[str, object]:
    by_name: dict[str, list[bool]] = {}
    for invoice, doc in items:
        for name, changed, paths in swaps(doc, invoice.words):
            flagged = flags(
                verify(changed, invoice.words, invoice.history.xml, invoice.history.records)
            )
            by_name.setdefault(name, []).append(any(p in flagged for p in paths))
    hits = [h for group in by_name.values() for h in group]
    return {
        "caught": _share(sum(hits), len(hits)),
        "by_swap": {k: _share(sum(v), len(v)) for k, v in sorted(by_name.items())},
    }


def evaluate(names: Sequence[str]) -> dict[str, object]:
    found, chosen = runs()
    positions = [RANGES[name] for name in names]
    dev = invoices(range(min(p.start for p in positions), max(p.stop for p in positions)))
    judged: dict[str, list[Judged]] = {}
    for run_name, docs in found.items():
        judged[run_name] = [judge(dev[seed], doc) for seed, doc in docs.items() if seed in dev]

    @cache
    def of_chosen() -> tuple[Judged, ...]:
        # A file with a text layer is judged by the text arm, a scan by the vision arm.
        return tuple(
            item
            for run_name in chosen
            for item in judged[run_name]
            if item.scan == ("llm-vision" in run_name)
        )

    report: dict[str, object] = {"chosen_runs": chosen, "bars": BARS, "ranges": {}}
    ranges: dict[str, object] = {}
    for name in names:
        inside = RANGES[name]
        mine = [j for j in of_chosen() if j.position in inside]
        others = [
            j
            for run_name, items in judged.items()
            if run_name not in chosen
            for j in items
            if j.position in inside
        ]
        every = [j for items in judged.values() for j in items if j.position in inside]
        ranges[name] = {
            "chosen": figures(mine),
            "other_runs": figures(others),
            "all_runs": figures(every),
            "injected_swaps": injected([(dev[j.seed], j.doc) for j in mine if not j.wrong]),
        }
    report["ranges"] = ranges
    return report


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m bap.eval.binding")
    parser.add_argument("--ranges", nargs="+", choices=RANGES, default=list(RANGES))
    parser.add_argument("--report", type=Path, default=REPORT)
    args = parser.parse_args()
    report = evaluate(args.ranges)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n")
    ranges = TypeAdapter(dict[str, dict[str, dict[str, JsonValue]]]).validate_python(
        report["ranges"]
    )
    for name, groups in ranges.items():
        for group in ("chosen", "other_runs"):
            print(name, group, groups[group]["errors_caught"], groups[group]["clean_flagged"])
        print(name, "injected", groups["injected_swaps"]["caught"])


if __name__ == "__main__":
    main()
