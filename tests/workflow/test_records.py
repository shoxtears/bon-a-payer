"""The books as the workflow reads them from the ERP."""

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from erp_harness import Erp, world
from workflow_harness import invoice_doc

from bap.contracts import (
    CheckName,
    CheckStatus,
    Company,
    Field,
    InvoiceReading,
    OrderLine,
    PartyFields,
    PurchaseOrder,
    SupplierRecord,
    Unit,
)
from bap.erp_client import ErpClient
from bap.match import run_checks
from bap.workflow.activities import load_records, named_orders


@pytest.fixture
def erp(tmp_path: Path) -> Iterator[Erp]:
    server = Erp(tmp_path)
    server.start()
    yield server
    server.kill()
    server.http.close()


@pytest.mark.parametrize("stated", [" CDE-9 ", "cde 9"])
async def test_an_order_of_another_supplier_fails_the_order_link(erp: Erp, stated: str) -> None:
    other = SupplierRecord(supplier_id="F002", company=Company(name="Acier Petit"))
    foreign = PurchaseOrder(
        number="CDE-9",
        supplier_id="F002",
        ordered_on=date(2026, 11, 1),
        lines=(
            OrderLine(
                article="VIS-8",
                description="Vis",
                unit=Unit.PIECE,
                quantity=Decimal(500),
                unit_price=Decimal("0.12"),
            ),
        ),
    )
    books = world()
    erp.load(
        books.model_copy(
            update={
                "suppliers": (*books.suppliers, other),
                "orders": (*books.orders, foreign),
            }
        )
    )
    doc = invoice_doc(order=stated).model_copy(
        update={"supplier": PartyFields(name=Field(value="Visserie Durand"))}
    )

    async with ErpClient(erp.url) as client:
        records = await load_records(client, "F001", named_orders(doc))

    assert [s.supplier_id for s in records.suppliers] == ["F001", "F002"]
    assert [o.number for o in records.orders if o.supplier_id == "F002"] == ["CDE-9"]
    checks = run_checks(InvoiceReading(xml=doc), records, date(2026, 12, 2))
    [link] = [c for c in checks if c.name is CheckName.ORDER_LINK]
    assert link.status is CheckStatus.FAILED
    assert "another supplier" in link.reason
