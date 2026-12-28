"""R10: is the document an ordinary invoice for goods?

Positive lists only. Whatever is not recognised goes to a person, so a kind of document that
nobody thought of does too.
"""

import re
import unicodedata

from rapidfuzz.distance import Levenshtein

from bap.contracts import (
    Adjustment,
    AdjustmentKind,
    CheckName,
    CheckResult,
    EvidenceSource,
    Field,
    InvoiceDoc,
    InvoiceReading,
)

from .findings import Findings
from .normalise import description, reference
from .values import read_text, shown


def _set(words: str) -> frozenset[str]:
    return frozenset(words.split())


# UNTDID 1001 "commercial invoice", the value of EN 16931 BT-3 for an invoice for goods.
_INVOICE_CODE = "380"
# The codes that EN 16931 allows in BT-3 (UNTDID 1001). They only tell ``failed`` from ``missing``.
_CODES = _set(
    "71 80 81 82 83 84 102 130 202 203 204 211 218 219 261 262 295 296 308 325 326 331 380 381 "
    "382 383 384 385 386 387 388 389 390 393 394 395 396 420 456 457 458 527 532 553 575 623 "
    "633 751 780 817 870 875 876 877 935"
)

# Titles of an ordinary invoice: UNTDID 1001 code 380, "facture" (Code de commerce L441-9), and
# the "VAT invoice" and "tax invoice" of English VAT law (HMRC VAT Notice 700).
_ORDINARY = (
    "facture",
    "facture commerciale",
    "facture de vente",
    "facture originale",
    "invoice",
    "commercial invoice",
    "sales invoice",
    "tax invoice",
    "vat invoice",
    "original invoice",
)
# Names of other documents, English from UNTDID 1001, French as service-public.fr and the French
# e-invoicing specifications write them. They too only tell ``failed`` from ``missing``.
_OTHER = (
    "avoir",
    "facture d avoir",
    "note de credit",
    "credit note",
    "note de debit",
    "debit note",
    "facture d acompte",
    "prepayment invoice",
    "facture pro forma",
    "facture proforma",
    "pro forma invoice",
    "proforma invoice",
    "facture rectificative",
    "corrected invoice",
    "partial invoice",
    "self billed invoice",
)
_MONTHS = (
    "janvier|f[ée]vrier|mars|avril|mai|juin|juillet|ao[ûu]t|septembre|octobre|novembre|d[ée]cembre"
    "|january|february|march|april|may|june|july|august|september|october|november|december"
)
DATE = (
    r"(?<!\d)(?:\d{4}-\d{2}-\d{2}|\d{1,2}[./-]\d{1,2}[./-](?:\d{4}|\d{2})"
    rf"|\d{{1,2}}(?:er)?\s+(?:{_MONTHS})\b\s+\d{{4}}|(?:{_MONTHS})\b\s+\d{{1,2}},?\s+\d{{4}})(?!\d)"
)
"""A date as French and English invoices print it, as a pattern that ignores case."""
_DATED = re.compile(rf"(?i)(?:(?<!\w)(?:du|dated|date|le|of)\b\s*:?\s*)?{DATE}")
_NUMBER_MARK = re.compile(r"^(?:n\s*°|(?:no|nr|numero|number|ref|n)\b)")
_SEPARATORS = " :.,;|/#()-\u2013\u2014"
_WORD = re.compile(r"[^\W\d_]{5,}")
# Shorter words are too close to other words to allow for a scan.
_DAMAGEABLE = 6

# Services that come with delivered goods (policy R5): UNTDID 7161.
_DELIVERY_CODES = _set("AAT ABL ABR ABS ABU ADC ADZ AED DL FC FH HD ID PC PL SAA SAD SH TV")
# The same services as French and English invoices name them.
_SERVICES = _set(
    "port livraison expedition transport emballage emballages conditionnement palettisation "
    "manutention messagerie affranchissement freight shipping delivery carriage postage "
    "packaging packing handling transportation haulage"
)
# Words that may stand with a service and change nothing.
_FILLERS = _set(
    "frais de d des du la le l et en au aux forfait participation supplement express "
    "standard and fee fees charge charges cost costs of the tva vat ht eur"
)


def _reads(found: str, word: str, scanned: bool) -> bool:
    """Whether ``found`` is ``word``. A scan may lose or change one character of a long word;
    it adds none, so that a plural stays another word."""
    if found == word:
        return True
    return (
        scanned
        and len(word) >= _DAMAGEABLE
        and len(found) <= len(word)
        and Levenshtein.distance(found, word, score_cutoff=1) <= 1
    )


def _numbers(rest: str, number: str | None) -> bool:
    """Whether ``rest`` is nothing, or the invoice number with or without its "n°". A word in the
    number other than a title may say what the document is: "AVOIR-2026-17"."""
    rest = rest.strip(_SEPARATORS)
    unmarked = _NUMBER_MARK.sub("", rest).strip(_SEPARATORS)
    if any(word not in _ORDINARY for word in _WORD.findall(unmarked)):
        return False
    return not unmarked or (number is not None and number in (reference(rest), reference(unmarked)))


def _follows(rest: str, number: str | None) -> bool:
    """Whether what follows a title is at most the invoice number that was read and a date.
    Anything else can change what the title means: "30 %", "2/3", "PRO"."""
    if "%" in rest:
        return False
    undated = (f"{rest[: d.start()]} {rest[d.end() :]}" for d in _DATED.finditer(rest))
    return any(_numbers(left, number) for left in (rest, *undated))


def _plain(text: str) -> str:
    """In small letters without accents."""
    decomposed = unicodedata.normalize("NFKD", text).casefold()
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _rests(line: str, titles: tuple[str, ...], scanned: bool) -> list[str]:
    """What is left of the line after one or two of ``titles`` at its start."""
    text = _plain(line)
    tokens = list(re.finditer(r"[^\W_]+", text))
    ends = {0}
    # Twice: "Facture / Invoice".
    for _ in range(2):
        for start in sorted(ends):
            for title in titles:
                words = title.split()
                found = tokens[start : start + len(words)]
                if len(found) == len(words) and all(
                    _reads(f[0], w, scanned) for f, w in zip(found, words, strict=True)
                ):
                    ends.add(start + len(words))
    return [text[tokens[end - 1].end() :] for end in sorted(ends - {0})]


def _check_code(found: Findings, doc: InvoiceDoc) -> None:
    code = read_text(doc.document_type)
    if code is None:
        found.miss("The XML states no document type code")
    elif code != _INVOICE_CODE:
        note = f"The XML has document type code {shown(code)}, and an invoice has 380"
        (found.fail if code in _CODES else found.miss)(note)


def _check_preceding(found: Findings, doc: InvoiceDoc) -> None:
    """EN 16931 BT-25: a credit note or a correction names the invoice it follows."""
    if doc.preceding_invoice != Field[str]():
        found.look("preceding_invoice")
        earlier = shown(doc.preceding_invoice.value or "")
        found.miss(f"The XML refers to an earlier invoice {earlier!r}")


def _check_headings(found: Findings, doc: InvoiceDoc) -> None:
    value = doc.document_type.value
    if value is None:
        found.miss("No title of an invoice was found on the page")
        return
    scanned = any(e.source is EvidenceSource.PAGE_IMAGE for e in doc.document_type.evidence)
    number = read_text(doc.number, reference)
    # The invoice number and the date often stand beside the title, in a cell of their own.
    others = [line for line in value.split("\n") if not _follows(_plain(line), number)]
    if not others:
        found.miss("No title of an invoice was found on the page")
    for line in others:
        if any(_follows(rest, number) for rest in _rests(line, _ORDINARY, scanned)):
            continue
        if _rests(line, _OTHER, scanned):
            found.fail(f"The page is headed {shown(line)!r}, which is no ordinary invoice")
        else:
            found.miss(f"The page shows {shown(line)!r} as or beside its title")


def _delivery_service(adjustment: Adjustment) -> bool:
    """By its text, and by its reason code if the XML states one: neither may say otherwise."""
    label = read_text(adjustment.label)
    if label is None:
        return False
    stated = adjustment.label.evidence
    codes = [e.text.strip() for e in stated if (e.xpath or "").endswith("ReasonCode")]
    if not all(code in _DELIVERY_CODES for code in codes):
        return False
    if codes and len(codes) == len(stated):
        return True
    words = [w for w in description(label).split() if not w.isdigit()]
    return any(w in _SERVICES for w in words) and all(w in _SERVICES | _FILLERS for w in words)


def _check_charges(found: Findings, doc: InvoiceDoc) -> None:
    for index, adjustment in enumerate(doc.adjustments):
        if adjustment.kind is not AdjustmentKind.CHARGE:
            continue
        found.look(f"adjustments.{index}.label")
        if not _delivery_service(adjustment):
            label = read_text(adjustment.label, shown)
            what = "without a label" if label is None else f"labelled {label!r}"
            found.miss(f"An extra charge {what} names no service that comes with delivery")


def check_document_type(reading: InvoiceReading) -> CheckResult:
    found = Findings(CheckName.DOCUMENT_TYPE)
    found.look("document_type")
    if reading.xml is not None:
        _check_code(found, reading.xml)
        _check_preceding(found, reading.xml)
        _check_charges(found, reading.xml)
    if reading.page is not None:
        _check_headings(found, reading.page)
        _check_charges(found, reading.page)
    return found.result("The document is an ordinary invoice")
