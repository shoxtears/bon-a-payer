"""``python -m services.erp.mcp_server``: read-only tools for the agent that looks for orders.

The database is opened read-only, so no tool can change the books. A run reads one supplier,
``BAP_SUPPLIER_ID``: a text on an invoice must not bring another one's records into the model's
context. Each refused read is appended to ``BAP_REFUSED_READS``, which no tool reads.
"""

import json
import os
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from services.erp import shapes
from services.erp.store import Store

MAX_ORDERS = 20
MAX_ARTICLES = 5
MAX_LINES = 100
MAX_RECEIPTS = 50
MAX_TEXT = 80
UNITS = {"PCE": "piece", "KG": "kilogram", "L": "litre", "M": "metre"}
STATES = {"O": "open", "S": "closed", "A": "cancelled"}
READ_ONLY = {"readOnlyHint": True}

mcp = FastMCP("erp-orders")


@contextmanager
def _books() -> Generator[Store]:
    store = Store(Path(os.environ.get("BAP_ERP_DB", "var/erp.sqlite3")), read_only=True)
    try:
        yield store
    finally:
        store.close()


def _is_bound(supplier_id: str) -> bool:
    return supplier_id == os.environ["BAP_SUPPLIER_ID"]


def _note_refusal(tool: str, **arguments: str) -> None:
    with open(os.environ["BAP_REFUSED_READS"], "a", encoding="utf-8") as file:
        file.write(json.dumps({"name": tool, "input": arguments}) + "\n")


def _iso(day: str) -> str:
    return date.fromisoformat(day).isoformat()


def _amount(order: shapes.Order, catalogue: list[shapes.Article]) -> Decimal | None:
    """Net value of the ordered quantities. None if a line has no price anywhere."""
    total = Decimal(0)
    for line in order.LIGNES:
        price = line.PU_HT or next(
            (
                a.PU_HT
                for a in catalogue
                if a.CODE_ART == line.CODE_ART
                and a.DT_DEB <= order.DT_CDE <= (a.DT_FIN or "99999999")
            ),
            None,
        )
        if price is None:
            return None
        total += Decimal(line.QTE_CDE) * Decimal(price)
    return total


@mcp.tool(annotations=READ_ONLY)
def search_open_orders(
    supplier_id: str,
    article: str | None = None,
    amount_min: Decimal | None = None,
    amount_max: Decimal | None = None,
    ordered_from: date | None = None,
    ordered_to: date | None = None,
) -> dict[str, object]:
    """Open orders of one supplier, newest first.

    ``amount`` is the net value of the ordered quantities, at the catalogue price for call-off
    lines. An order whose amount is unknown (null) passes the amount filters.
    """
    if not _is_bound(supplier_id):
        _note_refusal("search_open_orders", supplier_id=supplier_id[:MAX_TEXT])
        raise ToolError(f"no supplier {supplier_id[:MAX_TEXT]}")
    with _books() as store:
        catalogue = store.articles(supplier_id)
        orders = store.orders(supplier_id)
    found: list[dict[str, object]] = []
    for order in sorted(orders, key=lambda o: (o.DT_CDE, o.NO_CDE), reverse=True):
        articles = [line.CODE_ART for line in order.LIGNES]
        ordered = date.fromisoformat(order.DT_CDE)
        amount = _amount(order, catalogue)
        if (
            order.ETAT != "O"
            or (article is not None and article not in articles)
            or (ordered_from is not None and ordered < ordered_from)
            or (ordered_to is not None and ordered > ordered_to)
            or (amount is not None and amount_min is not None and amount < amount_min)
            or (amount is not None and amount_max is not None and amount > amount_max)
        ):
            continue
        found.append(
            {
                "number": order.NO_CDE,
                "ordered_on": ordered.isoformat(),
                "amount": None if amount is None else format(amount, "f"),
                "currency": order.DEV,
                "articles": articles[:MAX_ARTICLES],
                "line_count": len(articles),
            }
        )
    return {"orders": found[:MAX_ORDERS], "matches": len(found)}


@mcp.tool(annotations=READ_ONLY)
def get_order(number: str) -> dict[str, object]:
    """One order with its lines, goods receipts and the quantity already billed per article."""
    with _books() as store:
        order = store.order(number)
        if order is not None and not _is_bound(order.CODE_FRS):
            _note_refusal("get_order", number=number[:MAX_TEXT])
            order = None  # answered as a number that does not exist
        if order is None:
            raise ToolError(f"no order {number[:MAX_TEXT]}")
        receipts = store.receipts(order.NO_CDE)  # not as the model spelled it
        invoices = store.invoices(order.CODE_FRS)
    billed: dict[str, Decimal] = {}
    for invoice in invoices:
        for line in invoice.LIGNES:
            if line.NO_CDE == order.NO_CDE:
                billed[line.CODE_ART] = billed.get(line.CODE_ART, Decimal(0)) + Decimal(line.QTE)
    return {
        "number": order.NO_CDE,
        "supplier_id": order.CODE_FRS,
        "ordered_on": _iso(order.DT_CDE),
        "status": STATES[order.ETAT],
        "currency": order.DEV,
        "lines": [
            {
                "article": line.CODE_ART,
                "description": line.LIB_ART[:MAX_TEXT],
                "unit": UNITS[line.UNITE],
                "quantity": line.QTE_CDE,
                "unit_price": line.PU_HT,
            }
            for line in order.LIGNES[:MAX_LINES]
        ],
        "receipts": [
            {
                "number": receipt.NO_BR,
                "received_on": _iso(receipt.DT_REC),
                "lines": [
                    {"article": line.CODE_ART, "accepted": line.QTE_ACC}
                    for line in receipt.LIGNES[:MAX_LINES]
                ],
            }
            for receipt in receipts[:MAX_RECEIPTS]
        ],
        "billed": {article: format(quantity, "f") for article, quantity in billed.items()},
        "truncated": len(order.LIGNES) > MAX_LINES or len(receipts) > MAX_RECEIPTS,
    }


@mcp.tool(annotations=READ_ONLY)
def get_supplier(supplier_id: str) -> dict[str, object]:
    """Name and identifiers of one supplier."""
    if not _is_bound(supplier_id):
        _note_refusal("get_supplier", supplier_id=supplier_id[:MAX_TEXT])
        raise ToolError(f"no supplier {supplier_id[:MAX_TEXT]}")
    with _books() as store:
        supplier = store.supplier(supplier_id)
    if supplier is None:
        raise ToolError(f"no supplier {supplier_id[:MAX_TEXT]}")
    return {
        "supplier_id": supplier.CODE_FRS,
        "name": supplier.RAISON_SOC[:MAX_TEXT],
        "siren": supplier.NO_SIREN,
        "vat_id": supplier.NO_TVA,
        "address": supplier.ADRESSE[:MAX_TEXT],
    }


if __name__ == "__main__":
    if unset := [n for n in ("BAP_SUPPLIER_ID", "BAP_REFUSED_READS") if not os.environ.get(n)]:
        raise SystemExit(f"set {' and '.join(unset)}: a run reads one supplier only")
    mcp.run("stdio", show_banner=False)
