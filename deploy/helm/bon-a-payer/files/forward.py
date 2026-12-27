"""``forward.py PORT:HOST:PORT ...``: pass connections on 127.0.0.1 on to another pod.

The ERP and the gateway answer only to the Host 127.0.0.1 and localhost, so the API and the
worker call them there. Bytes and the end of a connection pass through as they are: a server
that hangs up without an answer still looks like one that did.
"""

import asyncio
import contextlib
import signal
import sys

CONNECT_SECONDS = 5.0


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        writer.write_eof()
    except OSError:
        writer.close()


async def listen(port: int, host: str, target: int) -> asyncio.Server:
    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(CONNECT_SECONDS):
                upstream_reader, upstream = await asyncio.open_connection(host, target)
        except OSError:  # includes the timeout
            writer.close()
            return
        await asyncio.gather(_pipe(reader, upstream), _pipe(upstream_reader, writer))
        for side in (writer, upstream):
            side.close()
            with contextlib.suppress(OSError):
                await side.wait_closed()

    return await asyncio.start_server(serve, "127.0.0.1", port)


def _stop(number: int, frame: object) -> None:
    sys.exit(0)


async def main(routes: list[str]) -> None:
    servers: list[asyncio.Server] = []
    for route in routes:
        port, host, target = route.split(":")
        servers.append(await listen(int(port), host, int(target)))
    print("forwarding", flush=True)
    await asyncio.gather(*(server.serve_forever() for server in servers))


if __name__ == "__main__":
    # Process 1 of a container ignores a signal that it has no handler for.
    signal.signal(signal.SIGTERM, _stop)
    asyncio.run(main(sys.argv[1:]))
