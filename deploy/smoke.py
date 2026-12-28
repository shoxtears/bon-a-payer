"""``python -m deploy.smoke``: on the cluster, an invoice is posted once, also when the worker
is deleted while it posts it, and a connection that no rule allows is refused.

It reaches the API through ``kubectl port-forward`` and needs the spare invoices of the demo
to be unsent; ``make deploy-local-down`` starts over.
"""

import argparse
import contextlib
import hashlib
import re
import subprocess
import tempfile
import time
from collections.abc import Generator
from pathlib import Path
from typing import Protocol

import httpx
from pydantic import BaseModel

from bap.demo import files

NAMESPACE = "bap"
CONTEXT = "kind-bap"
USER = "smoke"
POSTED_WITHIN = 360.0
"""Seconds. After a crash the worker waits out the ERP's delay and a margin of 30 s."""
NOT_GOING_TO_POST = ("held", "awaiting_review", "unresolved", "discrepant", "gone")
CONNECT = """
import socket, sys
address = socket.getaddrinfo(sys.argv[1], int(sys.argv[2]), type=socket.SOCK_STREAM)[0][4]
try:
    socket.create_connection(address[:2], timeout=5).close()
    print("open")
except OSError:
    print("closed")
"""
"""Run in a pod. A name that does not resolve is an error and says nothing about the rules."""


class SmokeFailed(Exception):
    """The cluster did not do what it must."""


class Runs(Protocol):
    def run(self, *args: str, seconds: float = 60) -> str: ...


class Kubectl:
    """``kubectl`` on the cluster of this project only: no command uses the user's own config."""

    def __init__(self, kubeconfig: Path) -> None:
        self.kubeconfig = kubeconfig

    def command(self, *args: str) -> list[str]:
        return [
            "kubectl",
            f"--kubeconfig={self.kubeconfig}",
            f"--context={CONTEXT}",
            f"--namespace={NAMESPACE}",
            *args,
        ]

    def run(self, *args: str, seconds: float = 60) -> str:
        done = subprocess.run(  # noqa: S603 (our own arguments)
            self.command(*args), capture_output=True, text=True, timeout=seconds, check=False
        )
        if done.returncode:
            raise SmokeFailed(f"kubectl {' '.join(args[:2])} failed: {done.stderr or done.stdout}")
        return done.stdout.strip()


class _Summary(BaseModel):
    phase: str
    posting_state: str | None
    reason: str


class _Detail(BaseModel):
    summary: _Summary


class _Received(BaseModel):
    id: str


class _Crashing(BaseModel):
    id: str
    reference: str


class _Ledger(BaseModel):
    entries: list[object]


def _ok(response: httpx.Response) -> bytes:
    if response.is_error:
        request = response.request
        raise SmokeFailed(
            f"{request.method} {request.url.path}: {response.status_code} {response.text}"
        )
    return response.content


def _summary(api: httpx.Client, document: str) -> _Summary:
    return _Detail.model_validate_json(_ok(api.get(f"/api/invoices/{document}"))).summary


def wait_posted(
    api: httpx.Client, document: str, seconds: float = POSTED_WITHIN, poll: float = 1
) -> None:
    until = time.monotonic() + seconds
    while True:
        found = _summary(api, document)
        if found.phase == "posted":
            return
        if found.phase in NOT_GOING_TO_POST:
            raise SmokeFailed(f"the invoice is {found.phase}: {found.reason}")
        if time.monotonic() >= until:
            raise SmokeFailed(f"the invoice is still {found.phase} after {seconds:.0f} s")
        time.sleep(poll)


def one_entry(api: httpx.Client, reference: str) -> None:
    answer = _ok(api.get("/api/ledger", params={"reference": reference}))
    found = len(_Ledger.model_validate_json(answer).entries)
    if found != 1:
        raise SmokeFailed(f"the ledger has {found} entries under {reference}, not one")


def fresh_spare(api: httpx.Client, folder: Path = files.FIXTURES) -> files.DemoInvoice:
    """A spare invoice that this cluster has not seen."""
    for invoice in files.manifest(folder).invoices:
        if invoice.group is not files.Group.SPARE:
            continue
        document = hashlib.sha256(files.content(invoice, folder)).hexdigest()
        if api.get(f"/api/invoices/{document}").status_code == 404:
            return invoice
    raise SmokeFailed("no unsent spare invoice is left: make deploy-local-down starts over")


def upload(api: httpx.Client, invoice: files.DemoInvoice, content: bytes) -> str:
    answer = api.post(
        "/api/invoices",
        files={"file": (invoice.file, content)},
        data={"received_on": invoice.received_on.isoformat()},
        headers={"X-User": USER},
    )
    return _Received.model_validate_json(_ok(answer)).id


def posting(api: httpx.Client) -> None:
    invoice = fresh_spare(api)
    assert invoice.reference is not None
    wait_posted(api, upload(api, invoice, files.content(invoice)))
    one_entry(api, invoice.reference)


def posting_with_a_crash(
    api: httpx.Client, cluster: Runs, settle: float = 3, poll: float = 0.5
) -> None:
    """The demo's button makes the ERP book late and hang up, and holds the worker right
    after the booking left. Here the pod is deleted at that point.
    """
    answer = api.post("/api/demo/crash-during-posting", headers={"X-User": USER}, timeout=60)
    crash = _Crashing.model_validate_json(_ok(answer))
    pods = ("get", "pods", "--selector=app.kubernetes.io/component=worker", "--output=name")
    old = cluster.run(*pods)
    until = time.monotonic() + POSTED_WITHIN
    while (found := _summary(api, crash.id)).posting_state != "dispatched":
        if time.monotonic() >= until or found.phase == "posted":
            raise SmokeFailed("the posting was not caught before the worker had finished it")
        time.sleep(poll)
    time.sleep(settle)  # the booking leaves in this time, and the worker is held for 30 s
    if _summary(api, crash.id).posting_state != "dispatched":
        raise SmokeFailed("the posting was settled before the worker could be deleted")
    cluster.run("delete", old, "--grace-period=1", "--wait=true", seconds=120)
    cluster.run("rollout", "status", "deployment/worker", "--timeout=180s", seconds=200)
    wait_posted(api, crash.id, poll=poll)
    one_entry(api, crash.reference)
    if cluster.run(*pods) == old:
        raise SmokeFailed("the worker pod was not replaced")


def check_network(cluster: Runs) -> None:
    """The API may call the ERP and may not call the gateway."""

    def connect(host: str, port: int) -> str:
        target = (host, str(port))
        return cluster.run(
            "exec", "deployment/api", "--container=api", "--", "python", "-c", CONNECT, *target
        )

    if connect("erp", 8201) != "open":
        raise SmokeFailed("the API cannot reach the ERP, so a refusal would prove nothing")
    if connect("gateway", 8202) != "closed":
        raise SmokeFailed("the API reached the gateway: the NetworkPolicy is not enforced")


def forwarded_port(said: str) -> int | None:
    found = re.search(r"Forwarding from 127\.0\.0\.1:(\d+) ->", said)
    return None if found is None else int(found[1])


@contextlib.contextmanager
def port_forward(cluster: Kubectl) -> Generator[str]:
    """The address of the API on this machine, on a free port."""
    command = cluster.command("port-forward", "deployment/api", ":8200")
    with tempfile.TemporaryFile("w+") as said:
        process = subprocess.Popen(command, stdout=said, stderr=subprocess.STDOUT)  # noqa: S603
        try:
            until = time.monotonic() + 30
            while True:
                said.seek(0)
                text = said.read()
                if port := forwarded_port(text):
                    break
                if process.poll() is not None or time.monotonic() >= until:
                    raise SmokeFailed(f"no port-forward to the API: {text}")
                time.sleep(0.2)
            yield f"http://127.0.0.1:{port}"
        finally:
            process.terminate()
            process.wait()


@contextlib.contextmanager
def step(name: str) -> Generator[None]:
    started = time.monotonic()
    print(f"{name} ...", flush=True)
    yield
    print(f"{name}: ok in {time.monotonic() - started:.0f} s", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kubeconfig", type=Path, required=True)
    cluster = Kubectl(parser.parse_args().kubeconfig)
    with step("a connection that no rule allows is refused"):
        check_network(cluster)
    with step("the demo's books are loaded and its invoices sent"):
        seed = ("python", "-m", "bap.demo.seed")
        print(
            cluster.run("exec", "deployment/api", "--container=api", "--", *seed, seconds=1900),
            flush=True,
        )
    with (
        port_forward(cluster) as url,
        httpx.Client(base_url=url, trust_env=False, timeout=30) as api,
    ):
        with step("an uploaded invoice is posted once"):
            posting(api)
        with step("a posting whose worker is deleted is in the ledger once"):
            posting_with_a_crash(api, cluster)


if __name__ == "__main__":
    try:
        main()
    except SmokeFailed as failed:
        raise SystemExit(f"smoke test failed: {failed}") from None
