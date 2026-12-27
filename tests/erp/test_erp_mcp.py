"""The order-finding agent can read orders and nothing else."""

import json
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from erp_harness import ROOT, Erp, environment, posting, world
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from fastmcp.exceptions import ToolError

from bap.contracts import Company, Records, SupplierRecord
from bap.erp_client import ErpClient

READ_TOOLS = {"search_open_orders", "get_order", "get_supplier"}


def two_suppliers() -> Records:
    """``world`` and a second supplier with one order of its own."""
    records = world()
    other = SupplierRecord(supplier_id="F002", company=Company(name="Boulons Petit"))
    theirs = records.orders[0].model_copy(update={"number": "CDE-9", "supplier_id": "F002"})
    return records.model_copy(
        update={"suppliers": (*records.suppliers, other), "orders": (*records.orders, theirs)}
    )


@pytest.fixture
def refused(tmp_path: Path) -> Path:
    return tmp_path / "refused.jsonl"


@pytest.fixture
async def mcp(erp: Erp, refused: Path) -> AsyncIterator[Client[StdioTransport]]:
    """The server as a run for supplier F001 starts it."""
    erp.load(two_suppliers())
    bound = {"BAP_SUPPLIER_ID": "F001", "BAP_REFUSED_READS": str(refused)}
    transport = StdioTransport(
        sys.executable,
        ["-m", "services.erp.mcp_server"],
        env=environment(erp.db, **bound),
        cwd=str(ROOT),
        keep_alive=False,
    )
    async with Client(transport) as client:
        yield client


async def call(mcp: Client[StdioTransport], tool: str, **arguments: object) -> Any:
    result = await mcp.call_tool(tool, arguments)
    return result.structured_content


async def test_server_exposes_exactly_the_read_tools(mcp: Client[StdioTransport]) -> None:
    tools = await mcp.list_tools()
    assert {tool.name for tool in tools} == READ_TOOLS
    assert all(tool.annotations and tool.annotations.read_only_hint for tool in tools)
    assert await mcp.list_resources() == []
    assert await mcp.list_resource_templates() == []
    assert await mcp.list_prompts() == []


async def numbers(mcp: Client[StdioTransport], **filters: object) -> list[str]:
    found = await call(mcp, "search_open_orders", supplier_id="F001", **filters)
    return [order["number"] for order in found["orders"]]


async def test_search_finds_open_orders_by_article_amount_and_date(
    mcp: Client[StdioTransport],
) -> None:
    assert await numbers(mcp) == ["CDE-2", "CDE-1"]  # newest first, open only
    assert await numbers(mcp, article="VIS-8") == ["CDE-1"]
    # CDE-2 is a call-off order: 100 litres at the catalogue price of 7.40.
    assert await numbers(mcp, amount_min="700", amount_max="740") == ["CDE-2"]
    assert await numbers(mcp, amount_max="120.00") == ["CDE-1"]
    assert await numbers(mcp, ordered_from=str(date(2026, 11, 4))) == ["CDE-2"]
    assert await numbers(mcp, ordered_to=str(date(2026, 11, 3))) == ["CDE-1"]


async def test_order_comes_with_lines_receipts_and_billed_quantities(
    mcp: Client[StdioTransport],
) -> None:
    order = await call(mcp, "get_order", number="CDE-1")
    assert order["status"] == "open"
    assert order["lines"] == [
        {
            "article": "VIS-8",
            "description": "Vis inox 8 mm",
            "unit": "piece",
            "quantity": "1000",
            "unit_price": "0.12",
        }
    ]
    assert order["receipts"] == [
        {
            "number": "BR-1",
            "received_on": "2026-11-10",
            "lines": [{"article": "VIS-8", "accepted": "600"}],
        }
    ]
    assert order["billed"] == {"VIS-8": "400"}


async def test_posted_lines_count_as_billed_and_a_duplicate_counts_twice(
    erp: Erp, mcp: Client[StdioTransport]
) -> None:
    request = posting("R")  # bills 150 of VIS-8 on CDE-1, where 400 are billed already
    async with ErpClient(erp.url) as client:
        await client.post(request)
        assert (await client.invoices("F001"))[-1].lines == request.lines
        assert (await call(mcp, "get_order", number="CDE-1"))["billed"] == {"VIS-8": "550"}

        await client.post(request)  # the ERP does not protect itself
        assert [i.lines for i in (await client.invoices("F001"))[1:]] == [request.lines] * 2
        assert (await call(mcp, "get_order", number="CDE-1"))["billed"] == {"VIS-8": "700"}


async def test_supplier_has_identity_and_no_bank_accounts(mcp: Client[StdioTransport]) -> None:
    supplier = await call(mcp, "get_supplier", supplier_id="F001")
    assert supplier["name"] == "Visserie Durand"
    assert "FR76" not in json.dumps(supplier)


async def test_search_result_is_bounded(erp: Erp, mcp: Client[StdioTransport]) -> None:
    records = world()
    first = records.orders[0]
    many = tuple(first.model_copy(update={"number": f"X-{i:03}"}) for i in range(60))
    erp.load(records.model_copy(update={"orders": many, "receipts": (), "invoices": ()}))
    found = await call(mcp, "search_open_orders", supplier_id="F001")
    assert len(found["orders"]) == 20
    assert found["matches"] == 62
    assert len(json.dumps(found)) < 5000


async def error(mcp: Client[StdioTransport], tool: str, **arguments: object) -> str:
    with pytest.raises(ToolError) as refusal:
        await mcp.call_tool(tool, arguments)
    return str(refusal.value)


def lines(file: Path) -> list[object]:
    return [json.loads(line) for line in file.read_text().splitlines()]


async def test_search_refuses_another_supplier(mcp: Client[StdioTransport], refused: Path) -> None:
    said = await error(mcp, "search_open_orders", supplier_id="F002", article="VIS-8")
    assert said == "no supplier F002"
    assert lines(refused) == [{"name": "search_open_orders", "input": {"supplier_id": "F002"}}]


async def test_supplier_of_another_code_is_refused(
    mcp: Client[StdioTransport], refused: Path
) -> None:
    said = await error(mcp, "get_supplier", supplier_id="F002")
    assert said == "no supplier F002"
    assert "Petit" not in said
    assert lines(refused) == [{"name": "get_supplier", "input": {"supplier_id": "F002"}}]


async def test_order_of_another_supplier_reads_as_no_order(
    mcp: Client[StdioTransport], refused: Path
) -> None:
    foreign = await error(mcp, "get_order", number="CDE-9")
    unknown = await error(mcp, "get_order", number="CDE-404")
    assert foreign == unknown.replace("CDE-404", "CDE-9")
    # only the order that exists was refused; the other is simply not there
    assert lines(refused) == [{"name": "get_order", "input": {"number": "CDE-9"}}]


async def test_answers_for_the_bound_supplier_are_unchanged(
    mcp: Client[StdioTransport], refused: Path
) -> None:
    assert await call(mcp, "get_supplier", supplier_id="F001") == {
        "supplier_id": "F001",
        "name": "Visserie Durand",
        "siren": "732829320",
        "vat_id": "FR44732829320",
        "address": "",
    }
    assert await numbers(mcp) == ["CDE-2", "CDE-1"]
    assert (await call(mcp, "get_order", number="CDE-1"))["supplier_id"] == "F001"
    assert not refused.exists()


@pytest.mark.parametrize("missing", ["BAP_SUPPLIER_ID", "BAP_REFUSED_READS"])
def test_server_refuses_to_start_without_its_binding(tmp_path: Path, missing: str) -> None:
    bound = {"BAP_SUPPLIER_ID": "F001", "BAP_REFUSED_READS": str(tmp_path / "refused.jsonl")}
    del bound[missing]
    started = subprocess.run(
        [sys.executable, "-m", "services.erp.mcp_server"],
        env=environment(tmp_path / "erp.sqlite3", **bound),
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert started.returncode != 0
    assert missing in started.stderr


async def test_an_order_asked_in_another_spelling_has_its_receipts_and_billed_quantities(
    mcp: Client[StdioTransport],
) -> None:
    order = await call(mcp, "get_order", number="cde 1")
    assert order == await call(mcp, "get_order", number="CDE-1")
    assert order["receipts"]
    assert order["billed"] == {"VIS-8": "400"}
