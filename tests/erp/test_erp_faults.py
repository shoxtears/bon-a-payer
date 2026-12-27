"""Every fault does what it says, judged by the ledger once late commits have landed."""

import time

import httpx
import pytest
from erp_harness import Erp, entry

LATE = 1.2


def book(erp: Erp, reference: str) -> httpx.Response:
    return erp.http.post("/api/ecritures", json=entry(reference))


def test_no_fault_books_once_and_returns_the_entry_number(erp: Erp) -> None:
    erp.fault("R", "none")
    response = book(erp, "R")
    assert response.status_code == 200
    assert [e["NO_ECR"] for e in erp.ledger("R")] == [response.json()["NO_ECR"]]


@pytest.mark.parametrize(("kind", "committed"), [("drop_response", 1), ("lost_request", 0)])
def test_closed_connection_without_an_answer(erp: Erp, kind: str, committed: int) -> None:
    erp.fault("R", kind)
    with pytest.raises(httpx.RemoteProtocolError, match="without sending a response"):
        book(erp, "R")
    time.sleep(LATE)
    assert len(erp.ledger("R")) == committed


@pytest.mark.parametrize(("kind", "committed"), [("error_500_before", 0), ("error_500_after", 1)])
def test_server_error(erp: Erp, kind: str, committed: int) -> None:
    erp.fault("R", kind)
    assert book(erp, "R").status_code == 500
    time.sleep(LATE)
    assert len(erp.ledger("R")) == committed


def test_late_commit_lands_after_its_delay(erp: Erp) -> None:
    erp.fault("R", "late_commit", LATE)  # longer than the documented limit of 0.6
    with pytest.raises(httpx.RemoteProtocolError):
        book(erp, "R")
    assert erp.ledger("R") == []
    time.sleep(LATE + 0.4)
    assert len(erp.ledger("R")) == 1


def test_late_commit_without_a_delay_takes_the_documented_limit(erp: Erp) -> None:
    erp.fault("R", "late_commit")
    with pytest.raises(httpx.RemoteProtocolError):
        book(erp, "R")
    assert erp.ledger("R") == []
    time.sleep(1.0)
    assert len(erp.ledger("R")) == 1


@pytest.mark.parametrize(("kind", "committed"), [("timeout", 1), ("timeout_no_commit", 0)])
def test_answer_far_too_late(erp: Erp, kind: str, committed: int) -> None:
    erp.fault("R", kind, LATE)
    with pytest.raises(httpx.ReadTimeout):
        erp.http.post("/api/ecritures", json=entry("R"), timeout=0.6)
    assert len(erp.ledger("R")) == committed  # decided before the caller gives up
    time.sleep(LATE)
    assert len(erp.ledger("R")) == committed


def test_reject_gives_a_business_reason_and_books_nothing(erp: Erp) -> None:
    erp.fault("R", "reject")
    response = book(erp, "R")
    assert response.status_code == 422
    assert response.json()["MOTIF"]
    assert erp.ledger("R") == []


def test_faults_are_queued_per_reference(erp: Erp) -> None:
    erp.fault("R", "error_500_before")
    erp.fault("R", "reject")
    assert book(erp, "OTHER").status_code == 200
    assert [book(erp, "R").status_code for _ in range(3)] == [500, 422, 200]


def test_request_headers_inject_nothing(erp: Erp) -> None:
    headers = {"x-fault": "reject", "x-bap-fault": "reject"}
    response = erp.http.post("/api/ecritures", json=entry("R"), headers=headers)
    assert response.status_code == 200
