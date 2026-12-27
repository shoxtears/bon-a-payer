"""The order-finding agent can read orders and nothing else."""

import json
import sys
from collections.abc import AsyncIterator
from datetime import date
from typing import Any

import pytest
from erp_harness import ROOT, Erp, environment, posting, world
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from bap.erp_client import ErpClient

READ_TOOLS = {"search_open_orders", "get_order", "get_supplier"}


@pytest.fixture
async def mcp(erp: Erp) -> AsyncIterator[Client[StdioTransport]]:
    erp.load(world())
    transport = StdioTransport(
        sys.executable,
        ["-m", "services.erp.mcp_server"],
        env=environment(erp.db),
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
