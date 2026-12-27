"""R2: who the supplier and the buyer are."""

import re
from dataclasses import dataclass

from bap.contracts import CheckName, CheckResult, Company, PartyFields, SupplierRecord

from .findings import Findings
from .normalise import company_name, identifier
from .values import read_text, shown

SIRET = re.compile(r"[0-9]{14}")
_LABELS = {"siren": "SIREN", "siret": "SIRET", "vat_id": "VAT number"}


@dataclass(frozen=True)
class Identifier:
    kind: str
    value: str


def read_identifiers(party: PartyFields) -> tuple[Identifier, ...]:
    fields = (("siren", party.siren), ("siret", party.siret), ("vat_id", party.vat_id))
    return tuple(
        Identifier(kind, value)
        for kind, field in fields
        if (value := read_text(field, identifier)) is not None
    )


def is_correct(read: Identifier, company: Company) -> bool | None:
    """None when the record holds nothing to compare with."""
    recorded = company.vat_id if read.kind == "vat_id" else company.siren
    expected = identifier(recorded or "")
    if not expected:
        return None
    if read.kind == "siret":  # one establishment of the company with this SIREN
        return SIRET.fullmatch(read.value) is not None and read.value[:9] == expected
    return read.value == expected


def is_name_of(name: str, company: Company) -> bool:
    return company_name(name) == company_name(company.name)


def read_name(party: PartyFields) -> str | None:
    """The name as written, or None when nothing in it can be compared."""
    return read_text(party.name, shown) if read_text(party.name, company_name) else None


def find_supplier(
    party: PartyFields, suppliers: tuple[SupplierRecord, ...]
) -> SupplierRecord | None:
    """By identifiers, else by name. None when no record or more than one record fits."""
    reads = read_identifiers(party)
    name = read_name(party)
    matches = [sum(is_correct(r, s.company) is True for r in reads) for s in suppliers]
    best = max(matches, default=0)
    if best:
        found = [s for s, count in zip(suppliers, matches, strict=True) if count == best]
        if len(found) > 1 and name is not None:
            found = [s for s in found if is_name_of(name, s.company)]
    else:
        found = [s for s in suppliers if name is not None and is_name_of(name, s.company)]
    return found[0] if len(found) == 1 else None


def _describe(role: str, read: Identifier) -> str:
    return f"{role} {_LABELS[read.kind]} {shown(read.value)}"


def _compare_identifiers(
    found: Findings, role: str, reads: tuple[Identifier, ...], company: Company
) -> None:
    for read in reads:
        verdict = is_correct(read, company)
        if verdict is None:
            found.miss(f"{_describe(role, read)} cannot be compared, the record has none")
        elif verdict:
            found.hold(f"{_describe(role, read)} is that of {company.name}")
        else:
            found.fail(f"{_describe(role, read)} is not that of {company.name}")


def _check_supplier(
    found: Findings,
    party: PartyFields,
    suppliers: tuple[SupplierRecord, ...],
    supplier: SupplierRecord | None,
) -> None:
    found.look("supplier.siren", "supplier.siret", "supplier.vat_id", "supplier.name")
    reads = read_identifiers(party)
    name = read_name(party)
    if reads and supplier is not None:
        _compare_identifiers(found, "Supplier", reads, supplier.company)
    elif reads:
        listed = ", ".join(_describe("Supplier", r) for r in reads)
        if any(all(is_correct(r, s.company) is True for r in reads) for s in suppliers):
            found.miss(f"{listed}: several supplier records fit")
        elif any(is_correct(r, s.company) is not None for r in reads for s in suppliers):
            found.fail(f"{listed}: no supplier on our books has these identifiers")
        else:
            found.miss(f"{listed}: no supplier record to compare with")
    elif name is None:
        found.miss("Neither a name nor an identifier of the supplier was read")
    elif any(is_name_of(name, s.company) for s in suppliers):
        found.miss(f"Supplier name {name} is on record but no supplier identifier was read")
    else:
        found.fail(f"Supplier name {name} is on no record and no supplier identifier was read")


def _check_buyer(found: Findings, party: PartyFields, buyer: Company) -> None:
    found.look("buyer.siren", "buyer.siret", "buyer.vat_id", "buyer.name")
    reads = read_identifiers(party)
    name = read_name(party)
    if reads:
        _compare_identifiers(found, "Buyer", reads, buyer)
    elif name is None:
        found.miss("Neither a name nor an identifier of the buyer was read")
    elif is_name_of(name, buyer):
        found.hold(f"Buyer name {name} is ours, {buyer.name}")
    else:
        found.fail(f"Buyer name {name} is not ours, {buyer.name}")


def check_identity(
    supplier_party: PartyFields,
    buyer_party: PartyFields,
    suppliers: tuple[SupplierRecord, ...],
    supplier: SupplierRecord | None,
    buyer: Company,
) -> CheckResult:
    found = Findings(CheckName.IDENTITY)
    _check_supplier(found, supplier_party, suppliers, supplier)
    _check_buyer(found, buyer_party, buyer)
    return found.result("Supplier and buyer are on record")
