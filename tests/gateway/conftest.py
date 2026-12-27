"""A fake Anthropic API on a local port, and real gateway processes in front of it."""

import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from gateway_fakes import SENTINEL_KEY, FakeUpstream, Gateway, Seen, StartGateway, free_port

ROOT = Path(__file__).parents[2]


@pytest.fixture
def upstream() -> Iterator[FakeUpstream]:
    fake = FakeUpstream()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            self._answer()

        def do_POST(self) -> None:
            self._answer()

        def _answer(self) -> None:
            body = self.rfile.read(int(self.headers.get("content-length", 0)))
            headers = {k.lower(): v for k, v in self.headers.items()}
            seen = Seen(self.command, self.path, headers, body)
            fake.seen.append(seen)
            reply = fake.respond(seen)
            try:
                if reply.chunks is None:
                    time.sleep(reply.pause)
                    self.send_response(reply.status)
                    self.send_header("content-type", reply.content_type)
                    self.send_header("content-length", str(len(reply.body)))
                    self.end_headers()
                    self.wfile.write(reply.body)
                    return
                self.send_response(reply.status)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                for chunk in reply.chunks:
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    time.sleep(reply.pause)
            except (BrokenPipeError, ConnectionResetError):
                pass

    class Server(ThreadingHTTPServer):
        request_queue_size = 128
        daemon_threads = True

    server = Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake.url = f"http://127.0.0.1:{server.server_address[1]}"
    yield fake
    server.shutdown()
    server.server_close()


@pytest.fixture
def key_file(tmp_path: Path) -> Path:
    path = tmp_path / "key.env"
    path.write_text(f"ANTHROPIC_API_KEY={SENTINEL_KEY}\n")
    return path


@pytest.fixture
def start_gateway(tmp_path: Path, upstream: FakeUpstream, key_file: Path) -> Iterator[StartGateway]:
    started: list[Gateway] = []

    def start(mode: str = "live", **env: str) -> Gateway:
        port = free_port()
        log = tmp_path / f"gateway-{port}.log"
        ledger = tmp_path / "spend.sqlite3"
        recordings = tmp_path / "recordings"
        child_env = {k: v for k, v in os.environ.items() if not k.startswith(("BAP_", "ANTHROPIC"))}
        child_env |= {
            "BAP_GATEWAY_MODE": mode,
            "BAP_GATEWAY_PORT": str(port),
            "BAP_LEDGER": str(ledger),
            "BAP_RECORDINGS": str(recordings),
            "BAP_KEY_FILE": str(key_file),
            "BAP_UPSTREAM_URL": upstream.url,
        } | env
        with log.open("wb") as out:
            process = subprocess.Popen(
                [sys.executable, "-m", "services.gateway"],
                cwd=ROOT,
                env=child_env,
                stdout=out,
                stderr=subprocess.STDOUT,
            )
        gateway = Gateway(f"http://127.0.0.1:{port}", process, log, ledger, recordings)
        started.append(gateway)
        deadline = time.monotonic() + 20
        while True:
            try:
                httpx.get(f"{gateway.url}/healthz").raise_for_status()
                return gateway
            except httpx.TransportError:
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(log.read_text()) from None
                time.sleep(0.05)

    yield start
    for gateway in started:
        if gateway.process.poll() is None:
            gateway.process.kill()
            gateway.process.wait(timeout=10)
