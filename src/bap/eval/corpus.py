"""``python -m bap.eval.corpus fetch|run``: H4, the ZUGFeRD corpus (protocol sections 5 and 7).

The truth of a file is what ``read_xml`` reads from its embedded XML. The frozen arm reads the
rendered page and never gets the XML. ``run`` needs the opened set and writes
``runs/corpus.jsonl.gz`` and ``reports/h4.json``. ``--rehearsal`` takes 60 Factur-X invoices of
dev in place of the corpus, with stored answers only.
"""

import argparse
import re
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from itertools import islice
from pathlib import Path
from typing import Literal

from pydantic import Field, JsonValue

from bap.contracts import (
    BankAccount,
    CatalogueEntry,
    CheckName,
    CheckResult,
    CheckStatus,
    Company,
    FileFormat,
    GoodsReceipt,
    History,
    InvoiceDoc,
    InvoiceLine,
    InvoiceReading,
    OrderLine,
    PartyFields,
    PurchaseOrder,
    ReceiptLine,
    Records,
    SupplierRecord,
    Unit,
)
from bap.eval import arms, baselines, confirm, data, fields, freeze, readings, results
from bap.eval import open as access
from bap.eval.arms import cached_words
from bap.eval.fields import Outcome
from bap.eval.judge import booked_wrongly, differing_values
from bap.extract.arms import PageReading
from bap.extract.evidence import Words
from bap.match.normalise import identifier, reference
from bap.match.values import read_number, read_text
from bap.pipeline import approves, assess, books_of, read_invoice, xml_of
from bap.read.page import Page
from bap.read.xml import UnreadableInvoice
from bap.risk.bootstrap import cluster_bootstrap
from bap.risk.calibrate import THRESHOLDS, Certificate
from bap.risk.decide import MONEY
from bap.verify import verify

REPOSITORY = "https://github.com/ZUGFeRD/corpus.git"
COMMIT = "031269e9c4f15dc1ce79da7e4b3f7dd5d294f059"
REHEARSAL_FILES = 60
INVENTED_ORDER = "PO-CORPUS-1"
"""The order number of the books for an invoice that states none."""
NO_DATE = date(2000, 1, 2)
"""The day of arrival of an invoice whose XML states no issue date."""


# --- The files --------------------------------------------------------------------------------


def listed(folder: Path) -> list[str]:
    """The PDF files outside folders named ``fail``."""
    found = (p.relative_to(folder) for p in folder.rglob("*") if p.suffix.lower() == ".pdf")
    return sorted(p.as_posix() for p in found if "fail" not in p.parts[:-1])


def manifest_of(folder: Path) -> data.CorpusManifest:
    files = tuple(
        data.CorpusFile(path=path, sha256=data.sha256((folder / path).read_bytes()))
        for path in listed(folder)
    )
    return data.CorpusManifest(repository=REPOSITORY, commit=COMMIT, count=len(files), files=files)


def fetch(source: str = REPOSITORY, folder: Path = data.CORPUS_FILES) -> int:
    """Fetch the pinned commit alone and compare its files with the manifest."""
    if Path(source).exists():
        source = str(Path(source).resolve())
    folder.mkdir(parents=True, exist_ok=True)
    if not (folder / ".git").exists():
        freeze.git(folder, "init", "-q")
    freeze.git(folder, "fetch", "-q", "--depth", "1", source, COMMIT)
    freeze.git(folder, "checkout", "-q", "--force", COMMIT)
    found = manifest_of(folder)
    if found != data.corpus_manifest():
        raise data.ManifestMismatch(f"{folder} differs from the manifest of the corpus")
    return found.count


# --- Fields -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Compared:
    supported: dict[str, Outcome]
    """By field path: the fields that a check reads and for which the XML states a value."""
    not_in_xml: tuple[str, ...]
    """What was read where the XML says nothing. No error."""


def compare(xml: InvoiceDoc, read: InvoiceDoc) -> Compared:
    scored = fields.score(xml, read).fields
    outcomes = {path: o for path, o in scored.items() if fields.relevant(path, xml)}
    stated = (Outcome.CORRECT, Outcome.WRONG, Outcome.MISSED)
    return Compared(
        supported={path: o for path, o in outcomes.items() if o in stated},
        not_in_xml=tuple(path for path, o in outcomes.items() if o is Outcome.INVENTED),
    )


_NUMBERS = frozenset(
    {"quantity", "unit_price", "vat_rate", "net", "amount", "rate", "base", "tax"}
    | {"total_net", "total_vat", "total_gross"}
)
_SYMBOLS = {"EUR": "€", "USD": "$", "GBP": "£"}
_MONTHS = tuple(
    names.split()
    for names in (
        "januar februar märz april mai juni juli august september oktober november dezember",
        "janvier février mars avril mai juin juillet août septembre octobre novembre décembre",
        "january february march april may june july august september october november december",
    )
)
# Thousands separator and decimal mark. Spaces do not count among page words.
_STYLES = (("", "."), ("", ","), (",", "."), (".", ","), ("'", "."))


def _number_forms(value: Decimal) -> Iterable[str]:
    exact = value.normalize().as_tuple().exponent
    stated = value.as_tuple().exponent
    assert isinstance(exact, int)
    assert isinstance(stated, int)
    fewest = max(-exact, 0)
    for places in {max(-stated, 0), fewest, max(fewest, 2)}:
        whole, _, decimals = f"{abs(value):,.{places}f}".partition(".")
        for group, mark in _STYLES:
            text = whole.replace(",", group) + (mark + decimals if decimals else "")
            yield from (f"-{text}", f"{text}-", f"\u2212{text}") if value < 0 else (text,)


def _date_forms(day: date) -> Iterable[str]:
    d, m, y = day.day, day.month, day.year
    yield day.isoformat()
    for dd in (f"{d}", f"{d:02}"):
        for mm in (f"{m}", f"{m:02}"):
            for sep in "./-":
                yield f"{dd}{sep}{mm}{sep}{y}"
                yield f"{dd}{sep}{mm}{sep}{y % 100:02}"
        german, french, english = (names[m - 1] for names in _MONTHS)
        yield from (f"{dd}. {german} {y}", f"{dd} {french} {y}", f"{dd} {english} {y}")
        yield f"{english} {dd}, {y}"
    if d == 1:
        yield f"1er {_MONTHS[1][m - 1]} {y}"


def _forms(path: str, value: str) -> Iterable[str]:
    """The usual ways to print a value of the XML."""
    name = path.rsplit(".", 1)[-1]
    if path.startswith(("order_references.", "ibans.")):
        return (value,)
    if name in _NUMBERS:
        return _number_forms(Decimal(value))
    if name == "issue_date":
        return _date_forms(date.fromisoformat(value))
    if name == "currency" and value in _SYMBOLS:
        return (value, _SYMBOLS[value])
    return (value,)


class Printed:
    """The words of a file, asked whether a value stands among them."""

    def __init__(self, pages: Sequence[Page]) -> None:
        folded = [
            replace(
                page,
                lines=tuple(
                    tuple(replace(word, text=word.text.casefold()) for word in line)
                    for line in page.lines
                ),
            )
            for page in pages
        ]
        self._words = Words(folded)

    def shows(self, path: str, value: str) -> bool:
        """Exactly: a value that differs from the OCR text in a character is not found."""
        return any(
            match.distance == 0
            for form in dict.fromkeys(_forms(path, value))
            for match in self._words.find(form.casefold())
        )


def _stated(document: JsonValue, path: str) -> str:
    """The value at a path of ``fields.score``, as text."""
    head, _, rest = path.partition(".")
    if head in ("order_references", "ibans"):
        return rest
    node = document
    for part in path.split("."):
        if isinstance(node, list):
            node = node[int(part)]
        else:
            assert isinstance(node, dict)
            node = node[part]
    return str(node)


# --- Scenarios --------------------------------------------------------------------------------

# Profile names, version marks and producer names in the file names of the corpus.
_JOINED = re.compile(
    r"basic[-_ ]wl|factur-x|v_1_0|mustang|gnuaccounting|intarsys|symtrax|atgp|(?<=\d)new(?![a-z])"
)
_MARKS = frozenset(
    {"zugferd", "facturx", "1p0", "2p0", "2p1", "basic", "basicwl", "en16931", "comfort"}
    | {"extended", "minimum", "xrechnung", "embedded", "withbom"}
)


def scenario(path: str) -> str:
    """What the file name says once profile, version and producer are taken away. A name that
    holds nothing else stays as it is.
    """
    stem = Path(path).stem.lower()
    words = [w for w in re.split(r"[\W_]+", _JOINED.sub(" ", stem)) if w and w not in _MARKS]
    return "-".join(words or [w for w in re.split(r"[\W_]+", stem) if w])


type Content = tuple[str, Decimal]
"""Invoice number (letters and digits) and total including VAT."""


def clusters(files: Sequence[tuple[str, Content | None]]) -> dict[str, tuple[str, ...]]:
    """Files of one name or of one content, by the names that they share."""
    parent = list(range(len(files)))

    def root(i: int) -> int:
        while parent[i] != i:
            i = parent[i]
        return i

    first: dict[str | Content, int] = {}
    for i, (path, content) in enumerate(files):
        for key in (scenario(path), content):
            if key is not None:
                parent[root(i)] = root(first.setdefault(key, i))
    members: dict[int, list[str]] = {}
    for i, (path, _) in enumerate(files):
        members.setdefault(root(i), []).append(path)
    return dict(
        sorted(
            (" + ".join(sorted({scenario(p) for p in paths})), tuple(paths))
            for paths in members.values()
        )
    )


def _content(doc: InvoiceDoc) -> Content | None:
    number = read_text(doc.number, reference)
    total = read_number(doc.total_gross)
    return None if number is None or total is None else (number, total)


# --- Books ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Billed:
    """A line that an order can be built from."""

    article: str
    description: str
    quantity: Decimal
    unit_price: Decimal
    vat_rate: Decimal | None


def _billed(line: InvoiceLine) -> _Billed | None:
    code, description = read_text(line.article), read_text(line.description)
    article = code or description
    quantity, price = read_number(line.quantity), read_number(line.unit_price)
    if article is None or quantity is None or price is None:
        return None
    return _Billed(article, description or article, quantity, price, read_number(line.vat_rate))


def _company(party: PartyFields) -> Company:
    siret = read_text(party.siret, identifier)
    return Company(
        name=read_text(party.name) or "",
        siren=read_text(party.siren, identifier) or (siret[:9] if siret else None),
        vat_id=read_text(party.vat_id, identifier),
    )


def books(doc: InvoiceDoc) -> tuple[Records, date]:
    """Books that agree with this XML, and the day the invoice arrives: its issue date.

    One order holds every line that has an article or description, a quantity and a unit price,
    and one receipt of the day before accepts all of it. Nothing is billed yet. The catalogue
    has each of these lines at its price and VAT rate, because the tax check asks for it.
    """
    arrived = doc.issue_date.value or NO_DATE
    before = arrived - timedelta(days=1)
    number = next((f.value for f in doc.order_references if f.value), INVENTED_ORDER)
    lines = [billed for line in doc.lines if (billed := _billed(line))]
    supplier = SupplierRecord(
        supplier_id="S-1",
        company=_company(doc.supplier),
        accounts=tuple(
            BankAccount(iban=f.value, valid_from=date.min) for f in doc.ibans if f.value
        ),
    )
    records = Records(
        buyer=_company(doc.buyer),
        suppliers=(supplier,),
        catalogue=tuple(
            CatalogueEntry(
                supplier_id=supplier.supplier_id,
                article=x.article,
                description=x.description,
                unit=Unit.PIECE,
                unit_price=x.unit_price,
                vat_rate=x.vat_rate,
                valid_from=date.min,
            )
            for x in lines
            if x.vat_rate is not None
        ),
        orders=(
            PurchaseOrder(
                number=number,
                supplier_id=supplier.supplier_id,
                ordered_on=before,
                lines=tuple(
                    OrderLine(
                        article=x.article,
                        description=x.description,
                        unit=Unit.PIECE,
                        quantity=x.quantity,
                        unit_price=x.unit_price,
                    )
                    for x in lines
                ),
            ),
        ),
        receipts=(
            GoodsReceipt(
                number="GR-1",
                order_number=number,
                received_on=before,
                lines=tuple(ReceiptLine(article=x.article, accepted=x.quantity) for x in lines),
            ),
        ),
    )
    return records, arrived


def _history(path: str, doc: InvoiceDoc) -> History:
    """The file in the shape that ``readings`` and ``judge`` take."""
    records, arrived = books(doc)
    return History(
        history_id=path,
        seed=0,
        received_on=arrived,
        records=records,
        page=None,
        xml=doc,
        file_format=FileFormat.FACTURX,
        layout=None,
        billed_orders=tuple(order.number for order in records.orders),
    )


# --- One row per file -------------------------------------------------------------------------


class Judged(results.Model):
    """The invoice as the system judges it against the books built from its XML."""

    checks: tuple[CheckResult, ...]
    approved: tuple[int, ...]
    """The thresholds at which it is posted without a person."""
    held: tuple[str, ...]
    """What holds it beside the checks."""
    differing: tuple[str, ...]
    """What the posting would hold and the XML does not say: header values and ``quantities``."""


class CorpusRow(results.Model):
    path: str
    sha256: str
    reason: str | None
    """Why the file is not scored."""
    cluster: str | None = None
    status: str | None = None
    """Of the page reading."""
    cost: Decimal = Decimal(0)
    latency: float | None = None
    outcomes: dict[str, Outcome] = Field(default_factory=dict)
    """Of the supported fields, by path."""
    printed: tuple[str, ...] = ()
    """The supported fields whose value stands on the page."""
    not_in_xml: tuple[str, ...] = ()
    values: JsonValue = None
    """What was read, without the evidence."""
    delivered: Judged | None = None
    """XML and page reading. None, like the two below, for a file without a line to order."""
    page: Judged | None = None
    """The page reading alone."""
    xml: Judged | None = None
    """The XML alone: what holds the file however well its page is read."""


def _judged(history: History, reading: InvoiceReading) -> Judged:
    judgement = assess(reading, history.records, history.received_on)
    held = [f"value not read: {name}" for name in judgement.values.missing()]
    held += ["a billed quantity not booked"] if judgement.unbooked else []
    differing = differing_values(history, judgement)
    if judgement.request and booked_wrongly(history, judgement.request):
        differing.append("quantities")
    return Judged(
        checks=judgement.checks,
        approved=tuple(t for t in THRESHOLDS if approves(judgement, t)),
        held=tuple(held),
        differing=tuple(differing),
    )


def _row(item: data.Item, reading: PageReading, cluster: str) -> CorpusRow:
    history, content = item.history, item.content
    doc = history.xml
    assert doc is not None
    compared = compare(doc, reading.doc)
    words = cached_words(content)
    shown, truth = Printed(words), baselines.document(doc)
    delivered = alone = xml = None
    if any(_billed(line) for line in doc.lines):
        records = history.records
        delivered = _judged(history, read_invoice(content, reading.doc, records, cached_words))
        bindings = verify(reading.doc, words, None, books_of(records, reading.doc))
        alone = _judged(history, InvoiceReading(page=reading.doc, bindings=bindings))
        xml = _judged(history, InvoiceReading(xml=doc))
    return CorpusRow(
        path=history.history_id,
        sha256=item.sha256,
        reason=None,
        cluster=cluster,
        status=reading.status,
        cost=reading.cost,
        latency=reading.latency,
        outcomes=compared.supported,
        printed=tuple(p for p in compared.supported if shown.shows(p, _stated(truth, p))),
        not_in_xml=compared.not_in_xml,
        values=baselines.document(reading.doc),
        delivered=delivered,
        page=alone,
        xml=xml,
    )


def rows(
    files: Sequence[tuple[str, bytes]], *, label: str, pending: Path, send: bool = True
) -> list[CorpusRow]:
    """Read every file with a readable XML and judge it. The others are only counted."""
    items: list[data.Item] = []
    unscored: dict[str, CorpusRow] = {}
    for path, content in files:
        try:
            doc = xml_of(content)
            reason = "no embedded XML" if doc is None else None
        except UnreadableInvoice as error:
            doc, reason = None, error.reason
        if doc is None:
            unscored[path] = CorpusRow(path=path, sha256=data.sha256(content), reason=reason)
        else:
            items.append(data.Item(_history(path, doc), content, data.sha256(content)))
    pages = readings.read_pages(items, label=label, pending=pending, send=send)
    docs = {i.history.history_id: i.history.xml for i in items}
    found = clusters([(path, _content(doc)) for path, doc in docs.items() if doc])
    cluster_of = {path: name for name, paths in found.items() for path in paths}
    scored: dict[str, CorpusRow] = {}
    for item in items:
        path = item.history.history_id
        scored[path] = _row(item, pages[path], cluster_of[path])
    return [scored.get(path) or unscored[path] for path, _ in files]


# --- The report -------------------------------------------------------------------------------


class Files(results.Model):
    pdf: int
    not_scored: dict[str, int]
    """By reason."""
    scored: int
    without_line_to_order: int
    matched: int


class Accuracy(results.Model):
    files: int
    """With a supported field of this kind."""
    supported: int
    correct: int
    accuracy: float | None
    """The share of each file's fields that is correct, averaged over the files."""
    interval: confirm.Range | None


class Hold(results.Model):
    check: str
    """``posting`` for what holds beside the checks."""
    result: str
    cause: Literal["page", "rule", "missing"]
    """``rule`` and ``missing``: the XML alone gives the same result, so the file breaks a rule
    of ours, or something is missing in the file or the books. ``page``: only with the page.
    """
    count: int


class AtStop(results.Model):
    stop: str
    """``0`` for threshold 0, else the alpha of the certified stop."""
    threshold: int | None
    approved: int
    straight_through: float | None
    interval: confirm.Range | None
    differing: dict[str, tuple[str, ...]]
    """Approved files whose posted header or quantities differ from the XML."""
    holds: tuple[Hold, ...]


class Matched(results.Model):
    files: int
    stops: tuple[AtStop, ...]


class H4(results.Report):
    files: Files
    clusters: dict[str, tuple[str, ...]]
    fields: dict[str, Accuracy]
    """By field name, and ``all``."""
    printed: dict[str, Accuracy]
    """The same over the fields whose value stands on the page."""
    not_in_xml: dict[str, int]
    delivered: Matched
    page: Matched


def _interval(
    groups: Sequence[str], values: Sequence[float]
) -> tuple[float | None, confirm.Range | None]:
    """Mean over files, with its interval by scenario."""
    if not values:
        return None, None
    found = cluster_bootstrap(groups, values, [1] * len(values), seed=baselines.SEED)
    interval = None if found is None else confirm.Range(low=found[0], high=found[1])
    return sum(values) / len(values), interval


def _accuracy(scored: Sequence[CorpusRow], *, printed: bool) -> dict[str, Accuracy]:
    """By field name: per file, how many supported fields there are and how many are right."""
    counts: dict[str, dict[str, tuple[int, int]]] = {}
    for row in scored:
        for path, outcome in row.outcomes.items():
            if printed and path not in row.printed:
                continue
            for name in ("all", fields.field_name(path)):
                by_file = counts.setdefault(name, {})
                supported, correct = by_file.get(row.path, (0, 0))
                by_file[row.path] = supported + 1, correct + (outcome is Outcome.CORRECT)
    cluster_of = {row.path: row.cluster or row.path for row in scored}
    found: dict[str, Accuracy] = {}
    for name, by_file in sorted(counts.items()):
        shares = [correct / supported for supported, correct in by_file.values()]
        mean, interval = _interval([cluster_of[path] for path in by_file], shares)
        found[name] = Accuracy(
            files=len(by_file),
            supported=sum(supported for supported, _ in by_file.values()),
            correct=sum(correct for _, correct in by_file.values()),
            accuracy=mean,
            interval=interval,
        )
    return found


def _holds(judged: Judged, xml: Judged, threshold: int | None) -> Iterable[tuple[str, str, str]]:
    """Check, result and cause of everything that holds the invoice at this threshold."""
    score = sum(c.status is CheckStatus.MISSING for c in judged.checks)
    reference_status = {c.name: c.status for c in xml.checks}
    for check in judged.checks:
        if check.status is CheckStatus.MISSING:
            # the other four checks hold only when there are too many of them
            if check.name not in MONEY and threshold is not None and score <= threshold:
                continue
        elif check.status is not CheckStatus.FAILED:
            continue
        cause = "page"
        if reference_status[check.name] is check.status:
            cause = "rule" if check.status is CheckStatus.FAILED else "missing"
        yield str(CheckName(check.name)), str(check.status), cause
    for note in judged.held:
        yield "posting", note, "missing" if note in xml.held else "page"


def _at_stop(
    matched: Sequence[tuple[CorpusRow, Judged, Judged]], stop: str, threshold: int | None
) -> AtStop:
    approved = [threshold is not None and threshold in j.approved for _, j, _ in matched]
    share, interval = _interval(
        [row.cluster or row.path for row, _, _ in matched], [float(a) for a in approved]
    )
    counted: Counter[tuple[str, str, str]] = Counter()
    for (_, judged, xml), passed in zip(matched, approved, strict=True):
        if not passed:
            counted.update(_holds(judged, xml, threshold))
    return AtStop(
        stop=stop,
        threshold=threshold,
        approved=sum(approved),
        straight_through=share,
        interval=interval,
        differing={
            row.path: judged.differing
            for (row, judged, _), passed in zip(matched, approved, strict=True)
            if passed and judged.differing
        },
        holds=tuple(
            Hold.model_validate({"check": check, "result": result, "cause": cause, "count": count})
            for (check, result, cause), count in sorted(counted.items())
        ),
    )


def _matched(
    scored: Sequence[CorpusRow],
    which: Literal["delivered", "page"],
    stops: Mapping[str, int | None],
) -> Matched:
    matched = [
        (row, judged, row.xml)
        for row in scored
        if (judged := row.delivered if which == "delivered" else row.page) and row.xml
    ]
    return Matched(
        files=len(matched),
        stops=tuple(_at_stop(matched, stop, threshold) for stop, threshold in stops.items()),
    )


def h4(run: results.Run, found: Sequence[CorpusRow], certified: Sequence[Certificate]) -> H4:
    scored = [row for row in found if row.reason is None]
    matched = sum(row.xml is not None for row in scored)
    stops = {"0": 0} | {str(c.stop.alpha): c.threshold for c in certified}
    members: dict[str, list[str]] = {}
    for row in scored:
        members.setdefault(row.cluster or row.path, []).append(row.path)
    return H4(
        run=run,
        files=Files(
            pdf=len(found),
            not_scored=dict(Counter(row.reason for row in found if row.reason)),
            scored=len(scored),
            without_line_to_order=len(scored) - matched,
            matched=matched,
        ),
        clusters={name: tuple(paths) for name, paths in sorted(members.items())},
        fields=_accuracy(scored, printed=False),
        printed=_accuracy(scored, printed=True),
        not_in_xml=dict(
            sorted(Counter(fields.field_name(p) for row in scored for p in row.not_in_xml).items())
        ),
        delivered=_matched(scored, "delivered", stops),
        page=_matched(scored, "page", stops),
    )


# --- Running ----------------------------------------------------------------------------------


def rehearsal_files() -> list[tuple[str, bytes]]:
    found = (
        (item.history.history_id, item.content)
        for item in data.dataset("dev")
        if item.history.file_format is FileFormat.FACTURX
    )
    return list(islice(found, REHEARSAL_FILES))


def run(area: results.Area) -> H4:
    """Read, judge and write the rows and ``h4.json``. The real run needs the opened set."""
    if not area.rehearsal:
        access.require_open(data.CORPUS)
    if not (area.reports / "calibration.json").exists():
        raise freeze.Refused("the certified stops are missing: calibration comes first")
    certified = confirm.certificates(area)
    files = rehearsal_files() if area.rehearsal else list(data.corpus_files())
    tag = f"{'rehearsal-' if area.rehearsal else ''}{data.CORPUS}"
    found = rows(
        files,
        label="rehearsal" if area.rehearsal else f"confirm-{data.CORPUS}",
        pending=arms.ANSWERS / f"pending-{tag}.json",
        send=not area.rehearsal,
    )
    results.write_rows(area.runs / f"{data.CORPUS}.jsonl.gz", found)
    opened = [] if area.rehearsal else access.openings(data.CORPUS)
    info = results.SetInfo(
        name=f"dev, stand-in for {data.CORPUS}" if area.rehearsal else data.CORPUS,
        sha256=data.sha256("\n".join(row.sha256 for row in found).encode()),
        history_sha256="",
        invoices=len(found),
        openings=len(opened),
        again=tuple(o.again for o in opened if o.again),
        statuses=dict(Counter(row.status or "not scored" for row in found)),
    )
    header = readings.run_header(
        area,
        [info],
        sum((row.cost for row in found), Decimal(0)),
        [row.latency for row in found if row.latency is not None],
    )
    report = h4(header, found, certified)
    results.write_report(area, "h4", report)
    return report


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m bap.eval.corpus")
    commands = parser.add_subparsers(dest="command", required=True)
    fetch_command = commands.add_parser("fetch", help="get the pinned commit into var/corpus")
    fetch_command.add_argument("--source", default=REPOSITORY, help="a remote or a local clone")
    run_command = commands.add_parser("run", help="read and judge the opened corpus")
    run_command.add_argument("--rehearsal", action="store_true", help="dev invoices stand in")
    args = parser.parse_args(argv)
    started = time.monotonic()
    try:
        if args.command == "fetch":
            print(f"{fetch(args.source)} files match the manifest")
        else:
            report = run(results.REHEARSAL if args.rehearsal else results.CONFIRMATORY)
            print(report.files.model_dump_json())
            overall = report.fields.get("all")
            print(f"{len(report.clusters)} scenarios; all fields: {overall}")
            print(f"{report.run.cost_usd} USD")
    except (
        freeze.Refused,
        readings.OverCap,
        LookupError,
        data.ManifestMismatch,
        data.SetClosed,
    ) as stop:
        parser.exit(2, f"{stop}\n")
    print(f"{time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    main()
