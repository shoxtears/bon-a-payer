"""A TCP relay between a worker and its ERP that can make the reads fail.

The ERP has no fault for reads. Bookings pass through untouched, so a connection that the ERP
closes without an answer is closed for the worker too.
"""

import asyncio
import contextlib
import json
import time
from pathlib import Path

from chaos.probe import READS

SERVER_ERROR = (
    b"HTTP/1.1 500 Internal Server Error\r\ncontent-length: 0\r\nconnection: close\r\n\r\n"
)


class ReadFaults:
    def __init__(self, directory: Path, erp_port: int) -> None:
        self.directory = directory
        self.erp_port = erp_port
        self.failed = 0
        self.url = ""
        self._server: asyncio.Server | None = None
        self._open: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.url = f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"

    async def stop(self) -> None:
        assert self._server is not None
        self._server.close()
        for task in self._open:
            task.cancel()
        await asyncio.gather(*self._open, return_exceptions=True)

    def _fault(self) -> str:
        try:
            armed = json.loads((self.directory / READS).read_text())
        except FileNotFoundError:
            return ""
        return armed["how"] if time.time() < armed["until"] else ""

    async def _serve(self, client: asyncio.StreamReader, answer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._open.add(task)
        erp: asyncio.StreamWriter | None = None
        back: asyncio.Task[None] | None = None
        try:
            while data := await client.read(65536):
                # The client sends one request at a time, so a chunk that starts a read starts
                # with its method.
                if data.startswith(b"GET /api/") and (fault := self._fault()):
                    self.failed += 1
                    if fault == "500":
                        answer.write(SERVER_ERROR)
                        await answer.drain()
                    else:
                        while await client.read(65536):  # never answer; the client gives up
                            pass
                    return
                if erp is None:
                    reader, erp = await asyncio.open_connection("127.0.0.1", self.erp_port)
                    back = asyncio.create_task(_copy(reader, answer))
                erp.write(data)
                await erp.drain()
        except ConnectionError:
            pass
        finally:
            if back is not None:
                back.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await back
            for writer in (erp, answer):
                if writer is not None:
                    writer.close()
            self._open.discard(task)


async def _copy(source: asyncio.StreamReader, target: asyncio.StreamWriter) -> None:
    with contextlib.suppress(ConnectionError):
        while data := await source.read(65536):
            target.write(data)
            await target.drain()
    target.close()
