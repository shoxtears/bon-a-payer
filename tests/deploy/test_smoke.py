"""The parts of ``deploy/smoke.py`` that need no cluster."""

import hashlib
import socket
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from bap.demo import files
from deploy import smoke

FIXTURES = Path(__file__).parents[2] / files.FIXTURES


def client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(base_url="http://127.0.0.1:1", transport=httpx.MockTransport(handler))


def invoices(*states: tuple[str, str | None]) -> httpx.Client:
    """An API whose invoice goes through these phases and posting states, one for each read."""
    left = list(states)

    def answer(request: httpx.Request) -> httpx.Response:
        phase, posting = left.pop(0) if len(left) > 1 else left[0]
        summary = {"phase": phase, "posting_state": posting, "reason": "because"}
        return httpx.Response(200, json={"summary": summary})

    return client(answer)


class Cluster:
    def __init__(self, *answers: str) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.answers = list(answers)

    def run(self, *args: str, seconds: float = 60) -> str:
        self.calls.append(args)
        return self.answers.pop(0) if self.answers else ""


def test_every_command_names_the_kubeconfig_and_the_cluster() -> None:
    command = smoke.Kubectl(Path("var/kind/kubeconfig")).command("get", "pods")
    assert command == [
        "kubectl",
        "--kubeconfig=var/kind/kubeconfig",
        "--context=kind-bap",
        "--namespace=bap",
        "get",
        "pods",
    ]


def test_waits_until_the_invoice_is_posted() -> None:
    api = invoices(("reading", None), ("posting", "dispatched"), ("posted", "confirmed"))
    smoke.wait_posted(api, "a", seconds=5, poll=0)


@pytest.mark.parametrize("phase", ["held", "awaiting_review", "unresolved", "discrepant", "gone"])
def test_an_invoice_that_will_not_be_posted_fails_at_once(phase: str) -> None:
    with pytest.raises(smoke.SmokeFailed, match=f"{phase}: because"):
        smoke.wait_posted(invoices((phase, None)), "a", seconds=60, poll=0)


def test_waiting_ends() -> None:
    with pytest.raises(smoke.SmokeFailed, match="after 0 s"):
        smoke.wait_posted(invoices(("reading", None)), "a", seconds=0, poll=0)


@pytest.mark.parametrize("found", [0, 2])
def test_anything_but_one_entry_fails(found: int) -> None:
    api = client(lambda request: httpx.Response(200, json={"entries": [{}] * found}))
    with pytest.raises(smoke.SmokeFailed, match=f"{found} entries"):
        smoke.one_entry(api, "BAP-1")


def test_the_first_spare_that_was_not_sent_is_taken() -> None:
    spares = [i for i in files.manifest(FIXTURES).invoices if i.group is files.Group.SPARE]
    used = hashlib.sha256(files.content(spares[0], FIXTURES)).hexdigest()

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200 if request.url.path.endswith(used) else 404, json={})

    assert smoke.fresh_spare(client(answer), FIXTURES) == spares[1]


def test_an_upload_names_the_person_and_the_day() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "abc", "new": True})

    spare = next(i for i in files.manifest(FIXTURES).invoices if i.group is files.Group.SPARE)
    assert smoke.upload(client(answer), spare, b"%PDF") == "abc"
    assert seen[0].headers["x-user"] == "smoke"
    assert spare.received_on.isoformat().encode() in seen[0].read()


def crashing(*states: tuple[str, str | None]) -> httpx.Client:
    """The API of the second posting: the crash button, the invoice and the ledger."""
    invoice = invoices(*states)

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"id": "abc", "reference": "BAP-2"})
        if request.url.path == "/api/ledger":
            return httpx.Response(200, json={"entries": [{}]})
        return invoice.get(request.url.path)

    return client(answer)


def test_the_worker_is_deleted_while_it_posts() -> None:
    api = crashing(
        ("reading", None),
        ("posting", "dispatched"),
        ("posting", "dispatched"),
        ("posted", "confirmed"),
    )
    cluster = Cluster("pod/worker-old", "", "", "pod/worker-new")
    smoke.posting_with_a_crash(api, cluster, settle=0, poll=0)
    deleted = [call for call in cluster.calls if call[0] == "delete"]
    assert deleted == [("delete", "pod/worker-old", "--grace-period=1", "--wait=true")]


def test_a_posting_that_ended_before_the_deletion_proves_nothing() -> None:
    api = crashing(("posting", "dispatched"), ("posted", "confirmed"))
    cluster = Cluster("pod/worker-old")
    with pytest.raises(smoke.SmokeFailed, match="before the worker"):
        smoke.posting_with_a_crash(api, cluster, settle=0, poll=0)
    assert not [call for call in cluster.calls if call[0] == "delete"]


def test_the_connection_script_tells_open_from_refused() -> None:
    def said(port: int) -> str:
        command = [sys.executable, "-c", smoke.CONNECT, "127.0.0.1", str(port)]
        done = subprocess.run(command, capture_output=True, text=True, check=True)  # noqa: S603
        return done.stdout.strip()

    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        assert said(port) == "open"
    assert said(port) == "closed"


def test_the_network_check_needs_one_open_and_one_refused_connection() -> None:
    smoke.check_network(Cluster("open", "closed"))
    with pytest.raises(smoke.SmokeFailed, match="not enforced"):
        smoke.check_network(Cluster("open", "open"))
    with pytest.raises(smoke.SmokeFailed, match="cannot reach"):
        smoke.check_network(Cluster("closed", "closed"))


def test_reads_the_forwarded_port() -> None:
    said = "Forwarding from 127.0.0.1:54321 -> 8200\nForwarding from [::1]:54321 -> 8200\n"
    assert smoke.forwarded_port(said) == 54321
    assert smoke.forwarded_port("Unable to listen") is None
