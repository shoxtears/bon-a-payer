"""What the reader makes of the whole ZUGFeRD corpus (github.com/ZUGFeRD/corpus).

    .venv/bin/python -I tests/read/corpus_report.py <corpus directory>

The files are untrusted and only ever read. ``--details`` adds, per file, the values that are
stated but were not read and the invoices whose amounts do not add up.
"""

import argparse
import logging
import xml.etree.ElementTree as ET
from collections import Counter
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel

from bap.contracts import AdjustmentKind, Field, InvoiceDoc
from bap.read import UnreadableInvoice, open_file, read_xml

COLUMNS = ("files", "XML", "read", "lines", "IBAN")


def document_type(xml: bytes) -> tuple[str, str]:
    """Profile and type code, which ``InvoiceDoc`` does not carry."""
    root = ET.fromstring(xml)  # noqa: S314  (only after read_xml accepted it)
    text = {e.tag.partition("}")[2]: e for e in reversed(list(root.iter()))}
    guideline = text.get("GuidelineSpecifiedDocumentContextParameter")
    profile = text.get("CustomizationID") if guideline is None else guideline[-1]
    header = text.get("ExchangedDocument", text.get("HeaderExchangedDocument"))
    codes = [
        e.text or ""
        for e in (root if header is None else header)
        if e.tag.endswith(("}TypeCode", "}InvoiceTypeCode"))
    ]
    version = {"CrossIndustryDocument": "ZUGFeRD 1.0", "Invoice": "UBL"}.get(
        root.tag.partition("}")[2], "CII"
    )
    name = "-" if profile is None else (profile.text or "-").strip()
    return f"{version} {name}", codes[0].strip() if codes else "none"


def unread(value: object, path: str) -> list[str]:
    if isinstance(value, Field):
        texts = [e.text for e in value.evidence]
        return [f"{path}={texts}"] if texts and value.value is None else []
    if isinstance(value, tuple):
        return [u for i, item in enumerate(value) for u in unread(item, f"{path}.{i}")]
    if isinstance(value, BaseModel):
        return [
            u for n in type(value).model_fields for u in unread(getattr(value, n), f"{path}.{n}")
        ]
    return []


def does_not_add_up(doc: InvoiceDoc) -> str:
    nets = [line.net.value for line in doc.lines]
    if not nets or None in nets or doc.total_net.value is None:
        return ""
    total = sum((n for n in nets if n is not None), Decimal(0))
    for a in doc.adjustments:
        amount = a.amount.value or Decimal(0)
        total += amount if a.kind is AdjustmentKind.CHARGE else -amount
    if abs(total - doc.total_net.value) <= Decimal("0.01"):
        return ""
    return f"lines and charges give {total}, total_net is {doc.total_net.value}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)  # pypdf warns about small faults in the files

    for suffix in (".pdf", ".xml"):
        table: dict[str, Counter[str]] = {}
        types: Counter[tuple[str, str]] = Counter()
        failures: list[str] = []
        details: list[str] = []
        files = sorted(p for p in args.corpus.rglob("*") if p.suffix.lower() == suffix)
        for path in files:
            name = str(path.relative_to(args.corpus))
            group, has_xml, doc, code = "no XML read", False, None, ""
            try:
                xml = open_file(path.read_bytes()).xml
                if xml is None:
                    failures.append(f"{name}: no invoice XML attached")
                else:
                    has_xml = True
                    doc = read_xml(xml)
                    group, code = document_type(xml)
            except UnreadableInvoice as error:
                group = "unreadable"
                failures.append(f"{name}: {error.reason}")
            row = table.setdefault(group, Counter())
            row["files"] += 1
            row["XML"] += has_xml
            if doc:
                row["read"] += 1
                row["lines"] += bool(doc.lines)
                row["IBAN"] += bool(doc.ibans)
                if code != "380":
                    types[(code, suffix)] += 1
                details += [f"{name}: {u}" for u in unread(doc, "doc")]
                if problem := does_not_add_up(doc):
                    details.append(f"{name}: {problem}")

        print(f"\n## {len(files)} {suffix[1:].upper()} files\n")
        print(f"| Version and profile | {' | '.join(COLUMNS)} |")
        print(f"|---|{'---|' * len(COLUMNS)}")
        total: Counter[str] = Counter()
        for group, row in sorted(table.items()):
            total.update(row)
            print(f"| {group} | {' | '.join(str(row[c]) for c in COLUMNS)} |")
        print(f"| total | {' | '.join(str(total[c]) for c in COLUMNS)} |")
        print("\nRead with a type other than 380:", {code: n for (code, _), n in types.items()})
        print("\nNot read:")
        print("\n".join(f"- {f}" for f in failures))
        if args.details:
            print("\nDetails:")
            print("\n".join(f"- {d}" for d in details))


if __name__ == "__main__":
    main()
