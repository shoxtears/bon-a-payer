import random
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import replace
from decimal import Decimal
from functools import cache
from pathlib import Path

import facturx
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
import pytest
from saxonche import PySaxonProcessor

from bap.contracts import FileFormat, History, InvoiceDoc
from bap.foundry import CLEAN, MAIN, SHIFT_LAYOUTS, HeldOut, Problem, forced, generate
from bap.foundry.kinds import Oddity
from bap.foundry.render import RenderedFile, render
from bap.foundry.render.content import distractors
from bap.foundry.world import apply_problem, build, draw_plan

LAYOUTS = [*MAIN.layouts, *SHIFT_LAYOUTS.layouts]
ROOT = Path(__file__).parents[2]


def only(spec, file_format: FileFormat):
    shares = {f"format_{f.value}": float(f is file_format) for f in FileFormat}
    return replace(spec, **shares)


def open_pdf(rendered: RenderedFile) -> pdfium.PdfDocument:
    assert rendered.media_type == "application/pdf"
    return pdfium.PdfDocument(rendered.content)


def page_text(rendered: RenderedFile) -> str:
    return "".join(page.get_textpage().get_text_range() for page in open_pdf(rendered))


def squeeze(text: str) -> str:
    return "".join(text.replace("\x02", "-").replace("\ufffe", "-").split())


# --- Determinism ------------------------------------------------------------------------------

DIGEST = """
import hashlib, sys
from dataclasses import replace
from bap.contracts import FileFormat
from bap.foundry import CLEAN, generate
from bap.foundry.render import render
for f in FileFormat:
    shares = {f"format_{g.value}": float(g is f) for g in FileFormat}
    content = render(generate(int(sys.argv[1]), replace(CLEAN, **shares))).content
    print(hashlib.sha256(content).hexdigest())
"""


def test_same_seed_same_bytes() -> None:
    def digests(hash_seed: str) -> str:
        return subprocess.run(  # noqa: S603
            [sys.executable, "-c", DIGEST, "11"],
            capture_output=True,
            text=True,
            check=True,
            env={"PYTHONHASHSEED": hash_seed},
            cwd=ROOT,
        ).stdout

    first = digests("1")
    assert first == digests("2")
    assert len(set(first.split())) == len(FileFormat)


# --- XML --------------------------------------------------------------------------------------

XSD = Path(facturx.__file__).parent / "xsd_and_schematron"


@pytest.fixture(scope="module")
def business_rules() -> Iterator[dict[str, object]]:
    """The compiled EN 16931 Schematron of CEN (UBL) and of Factur-X (CII)."""
    with PySaxonProcessor(license=False) as processor:
        xslt = processor.new_xslt30_processor()
        sheets = {
            "ubl": XSD / "ubl-2.1/EN16931-UBL-validation.xslt",
            "cii": XSD / "facturx-en16931/FACTUR-X_EN16931.xslt",
        }
        compiled = {k: xslt.compile_stylesheet(stylesheet_file=str(v)) for k, v in sheets.items()}
        yield {"processor": processor, **compiled}


def failed_rules(business_rules: dict[str, object], syntax: str, xml: bytes) -> set[str]:
    processor = business_rules["processor"]
    node = processor.parse_xml(xml_text=xml.decode())
    report = business_rules[syntax].transform_to_string(xdm_node=node)
    failed: set[str] = set()
    for part in report.split("<svrl:failed-assert")[1:]:
        head = part.split("</svrl:failed-assert>")[0]
        if 'flag="warning"' not in head:
            failed.add(head.split("<svrl:text>")[1].split("</svrl:text>")[0].strip()[:90])
    return failed


def rule_ids(failures: set[str]) -> set[str]:
    return {f.split("]")[0].lstrip("[").split(" ")[0] for f in failures}


def unavoidable(history: History) -> set[str]:
    """Rules a truthful XML of a clean history cannot meet (see the task report)."""
    doc = history.xml
    assert doc
    rules: set[str] = set()
    nets = sum((line.net.value or 0 for line in doc.lines), Decimal(0))
    for a in doc.adjustments:
        sign = 1 if a.kind == "charge" else -1
        nets += sign * (a.amount.value or 0)
    assert doc.total_net.value is not None
    assert doc.total_vat.value is not None
    if doc.total_net.value != nets:
        rules.add("BR-CO-13")
    if doc.total_gross.value != doc.total_net.value + doc.total_vat.value:
        rules.add("BR-CO-15")
    foreign = history.records.suppliers[0].company.siren is None
    if foreign and doc.supplier.vat_id.value is None:
        rules |= {"BR-IC-02", "BR-IC-03", "BR-IC-04"}
    return rules


def clean_histories(file_format: FileFormat) -> list[History]:
    spec = only(CLEAN, file_format)
    home = [generate(seed, spec) for seed in range(60)]
    abroad = [generate(seed, replace(spec, eu_supplier=0.999)) for seed in range(100, 120)]
    return home + abroad


def test_facturx_validates(business_rules: dict[str, object]) -> None:
    clean = 0
    for history in clean_histories(FileFormat.FACTURX):
        rendered = render(history)
        pdf = open_pdf(rendered)
        assert pdf.count_attachments() == 1
        attachment = pdf.get_attachment(0)
        assert attachment.get_name() == "factur-x.xml"
        xml = bytes(attachment.get_data())
        facturx.xml_check_xsd(xml, flavor="factur-x", level="en16931")
        failures = failed_rules(business_rules, "cii", xml)
        assert rule_ids(failures) <= unavoidable(history), (history.seed, failures)
        clean += not failures
        for marker in (b"pdfaid:part>3<", b"pdfaid:conformance>B<", b"/OutputIntent", b"/ID"):
            assert marker in rendered.content
        assert b"/Helvetica" not in rendered.content
    assert clean >= 60


def test_ubl_validates(business_rules: dict[str, object]) -> None:
    clean = 0
    for history in clean_histories(FileFormat.UBL):
        rendered = render(history)
        assert rendered.media_type == "application/xml"
        assert rendered.filename.endswith(".xml")
        facturx.xml_check_xsd(rendered.content, flavor="ubl-2.1", level="invoice")
        failures = failed_rules(business_rules, "ubl", rendered.content)
        assert rule_ids(failures) <= unavoidable(history), (history.seed, failures)
        clean += not failures
    assert clean >= 60


@pytest.mark.parametrize("file_format", [FileFormat.FACTURX, FileFormat.UBL])
def test_credit_note_has_its_own_document_type(
    business_rules: dict[str, object], file_format: FileFormat
) -> None:
    history = generate(3, only(forced(MAIN, HeldOut.CREDIT_NOTE), file_format))
    rendered = render(history)
    if file_format is FileFormat.UBL:
        xml = rendered.content
        assert b"CreditNoteTypeCode>381<" in xml
        facturx.xml_check_xsd(xml, flavor="ubl-2.1", level="creditnote")
        syntax = "ubl"
    else:
        xml = bytes(open_pdf(rendered).get_attachment(0).get_data())
        assert b"TypeCode>381<" in xml
        assert "Avoir" in page_text(rendered)
        syntax = "cii"
    assert rule_ids(failed_rules(business_rules, syntax, xml)) <= unavoidable(history)


# --- Pages ------------------------------------------------------------------------------------

MONTHS_FR = "janvier février mars avril mai juin juillet août septembre octobre novembre décembre"
MONTHS_EN = "January February March April May June July August September October November December"
UNITS = {"H87": ("pce", "U", "pc", "pcs"), "KGM": ("kg",), "LTR": ("L", "l"), "MTR": ("m", "ml")}


def numbers(value: Decimal) -> set[str]:
    whole, _, fraction = f"{value:f}".partition(".")
    found: set[str] = set()
    for thousands, point in (("", ","), (" ", ","), (".", ","), (",", ".")):
        grouped = f"{int(whole):,}".replace(",", thousands)
        found.add(grouped + point + fraction if fraction else grouped)
    return found


def expected(doc: InvoiceDoc) -> Iterator[tuple[str, set[str]]]:
    """Each value of ``doc`` with the ways a page may write it."""
    assert doc.issue_date.value
    day = doc.issue_date.value
    yield (
        "date",
        {
            f"{day:%d/%m/%Y}",
            f"{day:%d.%m.%y}",
            f"{day:%Y-%m-%d}",
            f"{day.day} {MONTHS_FR.split()[day.month - 1]} {day.year}",
            f"{day.day} {MONTHS_EN.split()[day.month - 1]} {day.year}",
        },
    )
    yield "currency", {"€", "EUR", "euros"}
    texts = [doc.number, *doc.order_references, *doc.ibans]
    for party in (doc.supplier, doc.buyer):
        texts += [party.name, party.siren, party.siret, party.vat_id]
    amounts = [doc.total_net, doc.total_vat, doc.total_gross]
    for line in doc.lines:
        texts += [line.article, line.description, line.order_reference]
        amounts += [line.quantity, line.unit_price, line.vat_rate, line.net]
        yield "unit", set(UNITS[line.unit.value or ""])
    for adjustment in doc.adjustments:
        texts.append(adjustment.label)
        amounts += [adjustment.amount, adjustment.vat_rate]
    for row in doc.vat_table:
        amounts += [row.rate, row.base, row.tax]
    for text in texts:
        if text.value is not None:
            yield "text", {text.value}
    for amount in amounts:
        if amount.value is not None:
            yield "amount", numbers(amount.value)


def assert_page_shows(history: History) -> None:
    assert history.page
    text = squeeze(page_text(render(history)))
    for what, ways in expected(history.page):
        assert any(squeeze(w) in text for w in ways), (history.seed, history.layout, what, ways)


def with_layout(history: History, layout: str) -> History:
    return history.model_copy(update={"layout": layout})


def test_xml_and_pdf_agree_unless_injected() -> None:
    for seed in range(40):
        history = generate(seed, only(CLEAN, FileFormat.FACTURX))
        assert history.page
        assert history.xml
        assert_page_shows(history)
        # A clean page differs from its XML only by leaving article codes out.
        without_codes = [
            d.model_copy(
                update={"lines": tuple(x.model_copy(update={"article": None}) for x in d.lines)}
            )
            for d in (history.page, history.xml)
        ]
        assert without_codes[0] == without_codes[1]
    # An injected mismatch reaches both halves as it is.
    for seed in range(20):
        spec = only(forced(MAIN, Problem.XML_PAGE_MISMATCH), FileFormat.FACTURX)
        history = generate(seed, spec)
        assert history.page != history.xml
        assert_page_shows(history)
        rendered = render(history)
        xml = bytes(open_pdf(rendered).get_attachment(0).get_data()).decode()
        assert history.xml
        assert history.xml.number.value
        assert f">{history.xml.number.value}<" in xml


@pytest.mark.parametrize("layout", LAYOUTS)
def test_every_value_is_printed_in_every_layout(layout: str) -> None:
    for seed in range(12):
        assert_page_shows(with_layout(generate(seed, only(CLEAN, FileFormat.PDF)), layout))


def test_shift_layouts_never_in_main() -> None:
    drawn = {draw_plan(seed, MAIN).layout for seed in range(3000)}
    assert drawn == {None, *MAIN.layouts}
    assert not set(MAIN.layouts) & set(SHIFT_LAYOUTS.layouts)
    assert len(set(LAYOUTS)) == 16
    base = generate(5, only(CLEAN, FileFormat.PDF))
    assert len({render(with_layout(base, x)).content for x in LAYOUTS}) == 16


@cache
def odd_histories() -> tuple[History, ...]:
    """Every harmless oddity, every problem, everything left out and a very long invoice."""
    spec = only(CLEAN, FileFormat.PDF)
    found: list[History] = []
    wanted = set(Oddity)
    seed = 0
    while wanted:
        history = generate(seed, spec)
        here = {o for o in wanted if f"oddity:{o}" in history.tags}
        if here:
            wanted -= here
            found.append(history)
        seed += 1
    for kind in (*Problem, *HeldOut):
        found.append(generate(7, only(forced(MAIN, kind), FileFormat.FACTURX)))
    everything = replace(
        draw_plan(1, spec),
        oddities=frozenset({Oddity.SEVERAL_ORDERS, Oddity.EXTRA_CHARGE, Oddity.ALLOWANCE,
                            Oddity.SEVERAL_ACCOUNTS, Oddity.UNUSUAL_VAT}),
    )  # fmt: skip
    nothing = replace(
        everything, no_bank_account=True, no_supplier_ids=True, no_order_number=True,
        no_article_codes=True, oddities=frozenset(),
    )  # fmt: skip
    found += [build(1, everything), build(1, nothing)]
    long = build(2, everything)
    assert long.page
    lines = (long.page.lines * 20)[:70]
    found.append(long.model_copy(update={"page": long.page.model_copy(update={"lines": lines})}))
    found.append(apply_problem(HeldOut.CREDIT_NOTE, long, random.Random(0)))  # noqa: S311
    return tuple(found)


def assert_text_is_clear(history: History) -> None:
    """Every text object stays on its page and off the others."""
    for number, page in enumerate(open_pdf(render(history))):
        width, height = page.get_size()
        boxes = [o.get_bounds() for o in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_TEXT])]
        where = (history.seed, history.layout, number)
        for left, bottom, right, top in boxes:
            assert min(left, bottom) >= 10, where
            assert right <= width - 10, where
            assert top <= height - 10, where
        boxes.sort()
        for i, (left, bottom, right, top) in enumerate(boxes):
            for other in boxes[i + 1 :]:
                if other[0] >= right - 0.5:
                    break
                shared = min(top, other[3]) - max(bottom, other[1])
                assert shared <= 0.5, (*where, (left, bottom, right, top), other)


@pytest.mark.parametrize("layout", LAYOUTS)
def test_every_layout_renders_every_oddity(layout: str) -> None:
    for history in odd_histories():
        assert_text_is_clear(with_layout(history, layout))
    long = with_layout(odd_histories()[-2], layout)
    assert len(open_pdf(render(long))) > 1
    assert_page_shows(long)


def test_scan_has_no_text_layer() -> None:
    for seed in range(8):
        history = generate(seed, only(CLEAN, FileFormat.SCAN))
        pdf = open_pdf(render(history))
        for page in pdf:
            assert page.get_textpage().get_text_range() == ""
            kinds = [o.type for o in page.get_objects()]
            assert kinds == [pdfium_c.FPDF_PAGEOBJ_IMAGE]
            (image,) = page.get_objects()
            dpi = image.get_px_size()[0] / page.get_size()[0] * 72
            assert 105 <= dpi <= 205


def test_distractors_are_harmless() -> None:
    def key(number: str) -> str:
        return "".join(c for c in number.upper() if c.isalnum())

    for seed in range(300):
        history = generate(seed, MAIN)
        extra = distractors(history)
        doc = history.page or history.xml
        assert doc
        taken = {key(o.number) for o in history.records.orders}
        taken |= {key(i.number) for i in history.records.invoices}
        taken |= {key(r.value or "") for r in (*doc.order_references, doc.number)}
        assert not {key(extra.delivery_note), key(extra.customer_number)} & taken
    for layout in LAYOUTS:
        history = with_layout(generate(4, only(CLEAN, FileFormat.PDF)), layout)
        assert history.page
        text = squeeze(page_text(render(history)))
        stated = [iban.value or "" for iban in history.page.ibans]
        for iban in stated:
            text = text.replace(iban, "")
        assert "IBAN:FR" not in text
        assert not [a.iban for a in history.records.suppliers[0].accounts if a.iban in text]
