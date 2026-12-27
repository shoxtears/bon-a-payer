"""R10: is the document an ordinary invoice for goods?

Positive lists only. Whatever is not recognised goes to a person, so a kind of document that
nobody thought of does too.
"""

import unicodedata

from rapidfuzz.distance import Levenshtein

from bap.contracts import (
    Adjustment,
    AdjustmentKind,
    CheckName,
    CheckResult,
    EvidenceSource,
    InvoiceDoc,
    InvoiceReading,
)

from .findings import Findings
from .normalise import description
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
_NUMBER_WORDS = frozenset({"n", "no", "nr", "numero", "number", "ref"})
_DATE_WORDS = _set(
    "du date dated janvier fevrier mars avril mai juin juillet aout septembre octobre novembre "
    "decembre january february march april june july august september october november "
    "december may"
)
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


def _reference(tokens: list[str]) -> bool:
    """Whether the words after a title are only its number and date."""
    numbered = False
    for i, token in enumerate(tokens):
        if any(c.isdigit() for c in token):
            continue
        if token in _NUMBER_WORDS:
            numbered = True
        # The letters of a number such as "n° FAC 26 6121".
        elif not (
            token in _DATE_WORDS
            or (numbered and len(token) <= 4 and any(c.isdigit() for c in "".join(tokens[i + 1 :])))
        ):
            return False
    return True


def _is_title(line: str, titles: tuple[str, ...], scanned: bool) -> bool:
    """Whether the line is one or two of ``titles``, with nothing but a number and a date."""
    tokens = description(unicodedata.normalize("NFKC", line)).split()
    ends = {0}
    # Twice: "Facture / Invoice".
    for _ in range(2):
        for start in sorted(ends):
            for title in titles:
                words = title.split()
                found = tokens[start : start + len(words)]
                if len(found) == len(words) and all(
                    _reads(f, w, scanned) for f, w in zip(found, words, strict=True)
                ):
                    ends.add(start + len(words))
    return any(_reference(tokens[end:]) for end in ends - {0})


def _check_code(found: Findings, doc: InvoiceDoc) -> None:
    code = read_text(doc.document_type)
    if code is None:
        found.miss("The XML states no document type code")
    elif code != _INVOICE_CODE:
        note = f"The XML has document type code {shown(code)}, and an invoice has 380"
        (found.fail if code in _CODES else found.miss)(note)


def _check_headings(found: Findings, doc: InvoiceDoc) -> None:
    value = doc.document_type.value
    if value is None:
        found.miss("No title of an invoice was found on the page")
        return
    scanned = any(e.source is EvidenceSource.PAGE_IMAGE for e in doc.document_type.evidence)
    for line in value.split("\n"):
        if _is_title(line, _ORDINARY, scanned):
            continue
        if _is_title(line, _OTHER, scanned):
            found.fail(f"The page is headed {shown(line)!r}, which is no ordinary invoice")
        else:
            found.miss(f"The page shows {shown(line)!r} as or beside its title")


def _delivery_service(adjustment: Adjustment) -> bool:
    label = read_text(adjustment.label)
    if label is None:
        return False
    stated = adjustment.label.evidence
    if stated and (stated[0].xpath or "").endswith("ReasonCode"):
        return label in _DELIVERY_CODES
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
        _check_charges(found, reading.xml)
    if reading.page is not None:
        _check_headings(found, reading.page)
        _check_charges(found, reading.page)
    return found.result("The document is an ordinary invoice")
