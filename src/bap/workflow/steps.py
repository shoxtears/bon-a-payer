"""The reading and judging steps, and a stand-in that answers from recorded files."""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from bap.contracts import (
    CheckResult,
    FieldBinding,
    InvoiceDoc,
    InvoiceReading,
    Model,
    OrderLink,
    Records,
    SupplierRecord,
)


class Threshold(Model):
    threshold: int | None = None
    """None means that nothing is certified."""
    alpha: Decimal | None = None


class Steps(Protocol):
    """``document`` is the SHA-256 of the file."""

    async def read_xml(self, document: str) -> InvoiceDoc | None: ...

    async def read_page(self, document: str) -> InvoiceDoc | None: ...

    async def verify_bindings(
        self, document: str, xml: InvoiceDoc | None, page: InvoiceDoc | None
    ) -> tuple[FieldBinding, ...]: ...

    async def identify_supplier(
        self, document: str, reading: InvoiceReading, suppliers: tuple[SupplierRecord, ...]
    ) -> str | None:
        """The ERP's code of the supplier among those on the books."""
        ...

    async def find_orders(
        self, document: str, reading: InvoiceReading, records: Records
    ) -> OrderLink | None: ...

    async def run_checks(
        self,
        document: str,
        reading: InvoiceReading,
        records: Records,
        received_on: date,
        link: OrderLink | None,
    ) -> tuple[CheckResult, ...]: ...

    async def current_threshold(self) -> Threshold: ...


class Recorded(Model):
    """What the steps answer for one document: the file ``<sha256>.json``."""

    supplier_id: str | None = None
    xml: InvoiceDoc | None = None
    page: InvoiceDoc | None = None
    bindings: tuple[FieldBinding, ...] = ()
    link: OrderLink | None = None
    checks: tuple[CheckResult, ...]
    checks_with_link: tuple[CheckResult, ...] | None = None


class RecordedSteps:
    """Answers from JSON files. ``threshold.json`` holds the threshold; without it, hold all."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _of(self, document: str) -> Recorded:
        return Recorded.model_validate_json((self.directory / f"{document}.json").read_bytes())

    async def read_xml(self, document: str) -> InvoiceDoc | None:
        return self._of(document).xml

    async def read_page(self, document: str) -> InvoiceDoc | None:
        return self._of(document).page

    async def verify_bindings(
        self, document: str, xml: InvoiceDoc | None, page: InvoiceDoc | None
    ) -> tuple[FieldBinding, ...]:
        return self._of(document).bindings

    async def identify_supplier(
        self, document: str, reading: InvoiceReading, suppliers: tuple[SupplierRecord, ...]
    ) -> str | None:
        return self._of(document).supplier_id

    async def find_orders(
        self, document: str, reading: InvoiceReading, records: Records
    ) -> OrderLink | None:
        return self._of(document).link

    async def run_checks(
        self,
        document: str,
        reading: InvoiceReading,
        records: Records,
        received_on: date,
        link: OrderLink | None,
    ) -> tuple[CheckResult, ...]:
        recorded = self._of(document)
        if link is not None and recorded.checks_with_link is not None:
            return recorded.checks_with_link
        return recorded.checks

    async def current_threshold(self) -> Threshold:
        file = self.directory / "threshold.json"
        return Threshold.model_validate_json(file.read_bytes()) if file.exists() else Threshold()
