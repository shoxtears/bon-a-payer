"""The forwarder beside the API and the worker, which lets them call the ERP and the gateway
on 127.0.0.1. What it must not change is how a call fails.
"""

import asyncio
import importlib.util
import subprocess
import sys
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path

SOURCE = Path(__file__).parents[2] / "deploy/helm/bon-a-payer/files/forward.py"
_spec = importlib.util.spec_from_file_location("forward", SOURCE)
assert _spec is not None
assert _spec.loader is not None
forward = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(forward)

Handler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


@asynccontextmanager
async def forwarded(handler: Handler) -> AsyncGenerator[int]:
    """The port of a forwarder in front of a server that runs ``handler``."""
    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    front = await forward.listen(0, "127.0.0.1", port)
    async with server, front:
        yield front.sockets[0].getsockname()[1]


async def ask(port: int, content: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(content)
    await writer.drain()
    async with asyncio.timeout(5):
        answer = await reader.read()
    writer.close()
    return answer


async def test_passes_both_ways() -> None:
    async def shout(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write((await reader.readexactly(5)).upper())
        writer.close()

    async with forwarded(shout) as port:
        assert await ask(port, b"hello") == b"HELLO"


async def test_a_server_that_hangs_up_is_seen_as_that() -> None:
    async def hang_up(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readexactly(4)
        writer.close()

    async with forwarded(hang_up) as port:
        assert await ask(port, b"book") == b""


async def test_an_unreachable_server_ends_the_connection() -> None:
    server = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()
    front = await forward.listen(0, "127.0.0.1", port)
    async with front:
        with suppress(ConnectionResetError):
            assert await ask(front.sockets[0].getsockname()[1], b"") == b""


def test_stops_on_sigterm() -> None:
    """It is process 1 of its container, where a signal without a handler is ignored."""
    command = [sys.executable, "-u", str(SOURCE), "0:127.0.0.1:1"]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as process:  # noqa: S603
        assert process.stdout is not None
        assert process.stdout.readline() == "forwarding\n"
        process.terminate()
        assert process.wait(5) == 0
