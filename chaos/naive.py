"""The loop a careful developer writes before learning what the ERP does.

It reads and judges an invoice with the same steps as the workflow, holds what the decision
holds, posts the rest, retries three times
with backoff on any error or timeout, and marks the job done. Its progress is in the database, a
job that is not done is taken up again after a restart, and one file is one job, however often it
is delivered. The second variant searches the ERP by our reference before each retry. The third
first waits out the delay within which the ERP promises to book, and then searches, so that
its search is never earlier than the promise, also after a restart of the process.

``python -m chaos.naive <lane directory> <database dsn> <erp url> retry|search|wait``
"""

import asyncio
import logging
import sys
from datetime import date
from pathlib import Path

from psycopg import AsyncConnection

from bap.contracts import InvoiceReading, Outcome, PostingRequest
from bap.erp_client import ErpClient
from bap.risk.decide import decide
from bap.workflow.activities import load_records, named_orders
from bap.workflow.documents import Documents
from bap.workflow.posting import build_request, values_of
from bap.workflow.probes import Point, Probe
from chaos.matrix import COMMIT_DELAY
from chaos.probe import probe_of, watch_parent
from chaos.settings import BACKOFF, TIMING
from chaos.steps import ChaosSteps

SCHEMA = """
CREATE TABLE IF NOT EXISTS naive_jobs (
    document text PRIMARY KEY,
    received_on date NOT NULL,
    status text NOT NULL DEFAULT 'new',  -- new, posting, done, failed
    sends integer NOT NULL DEFAULT 0
)
"""


class Loop:
    def __init__(
        self, directory: Path, dsn: str, erp_url: str, search: bool, wait: bool = False
    ) -> None:
        self.dsn = dsn
        self.erp_url = erp_url
        self.search = search
        self.wait = wait
        self.steps = ChaosSteps(directory / "recorded")
        self.documents = Documents(directory / "documents")
        self.probe: Probe = probe_of(directory)

    async def run(self) -> None:
        while True:
            async with await AsyncConnection.connect(self.dsn) as connection:
                cursor = await connection.execute(
                    "SELECT document, received_on FROM naive_jobs"
                    " WHERE status IN ('new', 'posting') LIMIT 1"
                )
                job = await cursor.fetchone()
            if job is None:
                await asyncio.sleep(0.05)
            else:
                await self.handle(*job)

    async def handle(self, document: str, received_on: date) -> None:
        for wait in (*BACKOFF, None):
            try:
                await self.attempt(document, received_on)
                return
            except Exception:
                logging.exception("attempt failed")
            if wait is not None:
                await asyncio.sleep(wait)
        await self._mark(document, "failed")
        await self.probe(Point.DISPATCH_AFTER)

    async def attempt(self, document: str, received_on: date) -> None:
        request = await self.read(document, received_on)
        if request is None:
            await self._mark(document, "failed")
            return
        async with ErpClient(self.erp_url, timeout=TIMING.http_timeout) as erp:
            if self.search and await self._sent_before(document):
                if self.wait:
                    await asyncio.sleep(COMMIT_DELAY)
                await self.probe(Point.RECONCILE_BEFORE)
                found = await erp.search(request.reference)
                await self.probe(Point.RECONCILE_AFTER)
                if found:
                    await self._record_posting(document)
                    return
                await self.probe("reconcile:between")
            await self.probe(Point.DISPATCH_BEFORE)
            await self._execute(
                "UPDATE naive_jobs SET status = 'posting', sends = sends + 1 WHERE document = %s",
                document,
            )
            await self.probe(Point.AFTER_MARK)
            await self.probe(Point.BEFORE_SEND)
            try:
                async with asyncio.timeout(TIMING.http_timeout):
                    await erp.post(request)
            finally:
                await self.probe(Point.AFTER_SEND)
        await self._record_posting(document)

    async def _record_posting(self, document: str) -> None:
        """The ERP has the invoice: its answer said so, or the search did."""
        await self.probe(Point.BEFORE_SETTLE)
        await self._mark(document, "done")
        await self.probe(Point.DISPATCH_AFTER)

    async def read(self, document: str, received_on: date) -> PostingRequest | None:
        """The posting to send, or None if the invoice is held.

        An invoice that was sent before was approved then. Judging it again would find its own
        entry in the books and call it a duplicate.
        """
        probe, steps = self.probe, self.steps
        await probe(Point.RECEIVE_BEFORE)
        self.documents.get(document)
        await probe(Point.RECEIVE_AFTER)
        await probe(Point.PARSE_BEFORE)
        xml = await steps.read_xml(document)
        await probe(Point.PARSE_AFTER)
        await probe(Point.EXTRACT_BEFORE)
        page = await steps.read_page(document)
        await probe(Point.EXTRACT_AFTER)
        await probe(Point.VERIFY_BEFORE)
        bindings = await steps.verify_bindings(document, xml, page)
        await probe(Point.VERIFY_AFTER)
        source = xml or page
        assert source is not None
        reading = InvoiceReading(xml=xml, page=page, bindings=bindings)
        await probe(Point.MATCH_BEFORE)
        async with ErpClient(self.erp_url) as erp:
            suppliers = await erp.suppliers()
            supplier_id = await steps.identify_supplier(document, reading, suppliers)
            records = await load_records(erp, supplier_id, named_orders(source))
        checks = await steps.run_checks(document, reading, records, received_on, None)
        await probe(Point.MATCH_AFTER)
        await probe(Point.DECIDE_BEFORE)
        certified = await steps.current_threshold()
        decision = decide(checks, certified.threshold, certified.alpha)
        await probe(Point.DECIDE_AFTER)
        if decision.outcome is Outcome.HOLD and not await self._sent_before(document):
            return None
        await probe(Point.PREPARE_BEFORE)
        async with ErpClient(self.erp_url) as erp:
            records = await load_records(erp, supplier_id)
        request = build_request(values_of(source, supplier_id), source, None, records)
        await probe(Point.PREPARE_AFTER)
        return request

    async def _sent_before(self, document: str) -> bool:
        async with await AsyncConnection.connect(self.dsn) as connection:
            cursor = await connection.execute(
                "SELECT sends > 0 FROM naive_jobs WHERE document = %s", (document,)
            )
            row = await cursor.fetchone()
        return bool(row and row[0])

    async def _mark(self, document: str, status: str) -> None:
        await self._execute(
            "UPDATE naive_jobs SET status = %s WHERE document = %s", status, document
        )

    async def _execute(self, statement: str, *values: str) -> None:
        async with await AsyncConnection.connect(self.dsn) as connection:
            await connection.execute(statement.encode(), values)


async def main(directory: Path, dsn: str, erp_url: str, variant: str) -> None:
    logging.basicConfig(level=logging.INFO)
    watch = asyncio.create_task(watch_parent())
    search = variant in ("search", "wait")
    await Loop(directory, dsn, erp_url, search, wait=variant == "wait").run()
    watch.cancel()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), *sys.argv[2:]))
