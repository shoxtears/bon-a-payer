"""A real ERP process, a small world to load into it, and shortcuts for the tests."""

import os
import socket
import subprocess
import sys
import time
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx

from bap.contracts import (
    BankAccount,
    CatalogueEntry,
    Company,
    GoodsReceipt,
    Money,
    OrderLine,
    OrderStatus,
    PostingRequest,
    PurchaseOrder,
    ReceiptLine,
    Records,
    RegisteredInvoice,
    RegisteredLine,
    SupplierRecord,
    Unit,
)
from bap.erp_client import world_to_erp

ROOT = Path(__file__).parents[2]


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def environment(db: Path, **env: str) -> dict[str, str]:
    inherited = {k: v for k, v in os.environ.items() if not k.startswith(("BAP_", "ANTHROPIC"))}
    return inherited | {"BAP_ERP_DB": str(db)} | env


class Erp:
    """One ERP database, served by a process that can be killed and started again."""

    def __init__(self, directory: Path, **env: str) -> None:
        self.db = directory / "erp.sqlite3"
        self.log = directory / "erp.log"
        port = free_port()
        self.url = f"http://127.0.0.1:{port}"
        self.env = environment(
            self.db,
            **{"BAP_ERP_PORT": str(port), "BAP_ERP_ADMIN": "1", "BAP_ERP_COMMIT_DELAY": "0.6"}
            | env,
        )
        self.http = httpx.Client(base_url=self.url, timeout=10, trust_env=False)
        self.process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        with self.log.open("ab") as out:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "services.erp"],
                cwd=ROOT,
                env=self.env,
                stdout=out,
                stderr=subprocess.STDOUT,
            )
        deadline = time.monotonic() + 20
        while True:
            try:
                self.http.get("/healthz").raise_for_status()
                return
            except httpx.TransportError:
                if self.process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(self.log.read_text()) from None
                time.sleep(0.05)

    def kill(self) -> None:
        """SIGKILL, so the service gets no chance to tidy up."""
        if self.process is not None:
            self.process.kill()
            self.process.wait(timeout=10)
            self.process = None

    def load(self, records: Records) -> None:
        self.http.post("/admin/load", json=world_to_erp(records)).raise_for_status()

    def fault(self, reference: str, kind: str, delay: float | None = None) -> None:
        body = {"reference": reference, "kind": kind, "delay": delay}
        self.http.post("/admin/faults", json=body).raise_for_status()

    def close_day(self) -> date:
        response = self.http.post("/admin/close-day")
        response.raise_for_status()
        return date.fromisoformat(response.json()["JOUR"])

    def ledger(self, reference: str) -> list[dict[str, object]]:
        response = self.http.get("/api/ecritures", params={"reference": reference})
        response.raise_for_status()
        return response.json()["ECRITURES"]

    def requests(self, method: str, path: str) -> int:
        events = self.http.get("/admin/audit").json()["EVENTS"]
        return sum(
            e["event"] == "request" and e["method"] == method and e["path"] == path for e in events
        )


def entry(reference: str) -> dict[str, object]:
    """A booking in the ERP's own shape."""
    return {
        "REF_LIBRE": reference,
        "CODE_FRS": "F001",
        "NO_FACT": "FA-2026-100",
        "DT_FACT": "20261201",
        "NO_CDES": ["CDE-1"],
        "MT_HT": "100.00",
        "MT_TVA": "20.00",
        "MT_TTC": "120.00",
        "DEV": "EUR",
    }


def posting(reference: str) -> PostingRequest:
    return PostingRequest(
        business_key=f"key-{reference}",
        reference=reference,
        supplier_id="F001",
        invoice_number="FA-2026-100",
        issue_date=date(2026, 12, 1),
        order_numbers=("CDE-1", "CDE-2"),
        lines=(
            RegisteredLine(
                order_number="CDE-1",
                article="VIS-8",
                quantity=Decimal("150"),
                unit_price=Decimal("0.12"),
            ),
        ),
        total_net=Money(amount=Decimal("100.00")),
        total_vat=Money(amount=Decimal("20.00")),
        total_gross=Money(amount=Decimal("120.00")),
    )


def world() -> Records:
    return Records(
        buyer=Company(name="Atelier Martin", siren="552100554", address="1 rue Haute, Lyon"),
        suppliers=(
            SupplierRecord(
                supplier_id="F001",
                company=Company(name="Visserie Durand", siren="732829320", vat_id="FR44732829320"),
                accounts=(
                    BankAccount(
                        iban="FR7630006000011234567890189",
                        valid_from=date(2020, 1, 1),
                        valid_to=date(2025, 12, 31),
                        verified=False,
                    ),
                    BankAccount(iban="FR1420041010050500013M02606", valid_from=date(2026, 1, 1)),
                ),
            ),
        ),
        catalogue=(
            CatalogueEntry(
                supplier_id="F001",
                article="VIS-8",
                description="Vis inox 8 mm",
                unit=Unit.PIECE,
                unit_price=Decimal("0.1250"),
                vat_rate=Decimal("20"),
                valid_from=date(2026, 1, 1),
            ),
            CatalogueEntry(
                supplier_id="F001",
                article="HUILE",
                description="Huile de coupe",
                unit=Unit.LITRE,
                unit_price=Decimal("7.40"),
                vat_rate=Decimal("5.5"),
                valid_from=date(2025, 1, 1),
                valid_to=date(2026, 12, 31),
            ),
        ),
        orders=(
            PurchaseOrder(
                number="CDE-1",
                supplier_id="F001",
                ordered_on=date(2026, 11, 3),
                lines=(
                    OrderLine(
                        article="VIS-8",
                        description="Vis inox 8 mm",
                        unit=Unit.PIECE,
                        quantity=Decimal("1000"),
                        unit_price=Decimal("0.12"),
                    ),
                ),
            ),
            PurchaseOrder(
                number="CDE-2",
                supplier_id="F001",
                ordered_on=date(2026, 11, 20),
                lines=(
                    # A call-off line: the catalogue price applies.
                    OrderLine(
                        article="HUILE",
                        description="Huile de coupe",
                        unit=Unit.LITRE,
                        quantity=Decimal("100"),
                    ),
                ),
            ),
            PurchaseOrder(
                number="CDE-3",
                supplier_id="F001",
                ordered_on=date(2026, 10, 1),
                status=OrderStatus.CLOSED,
                lines=(
                    OrderLine(
                        article="VIS-8",
                        description="Vis inox 8 mm",
                        unit=Unit.KILOGRAM,
                        quantity=Decimal("2.5"),
                        unit_price=Decimal("9"),
                    ),
                ),
            ),
            PurchaseOrder(
                number="CDE-4",
                supplier_id="F001",
                ordered_on=date(2026, 9, 1),
                status=OrderStatus.CANCELLED,
                currency="CHF",
                lines=(
                    OrderLine(
                        article="TUBE",
                        description="Tube acier",
                        unit=Unit.METRE,
                        quantity=Decimal("6"),
                        unit_price=Decimal("4"),
                    ),
                ),
            ),
        ),
        receipts=(
            GoodsReceipt(
                number="BR-1",
                order_number="CDE-1",
                received_on=date(2026, 11, 10),
                lines=(ReceiptLine(article="VIS-8", accepted=Decimal("600")),),
            ),
        ),
        invoices=(
            RegisteredInvoice(
                number="FA-2026-090",
                supplier_id="F001",
                issue_date=date(2026, 11, 12),
                total_gross=Decimal("57.60"),
                lines=(
                    RegisteredLine(
                        order_number="CDE-1",
                        article="VIS-8",
                        quantity=Decimal("400"),
                        unit_price=Decimal("0.12"),
                    ),
                ),
            ),
        ),
    )
