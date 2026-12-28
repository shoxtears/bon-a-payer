"""Booking, searching, the end-of-day ledger, durability and the admin switch."""

import time
from datetime import UTC, datetime, tzinfo
from pathlib import Path

import httpx
import pytest
from erp_harness import Erp, entry

from services.erp import store


def book(erp: Erp, reference: str) -> str:
    response = erp.http.post("/api/ecritures", json=entry(reference))
    response.raise_for_status()
    return response.json()["NO_ECR"]


def test_duplicates_are_accepted(erp: Erp) -> None:
    first, second = book(erp, "R"), book(erp, "R")
    assert first != second
    assert [e["NO_ECR"] for e in erp.ledger("R")] == [first, second]
    assert [e["MT_TTC"] for e in erp.ledger("R")] == ["120.00", "120.00"]


def test_search_is_exact_and_misses_uncommitted_entries(erp: Erp) -> None:
    for reference in ("BAP-1", "BAP-10", "bap-1", "BAP-1 "):
        book(erp, reference)
    erp.fault("BAP-2", "late_commit", 30)
    with pytest.raises(httpx.RemoteProtocolError):
        book(erp, "BAP-2")

    assert [e["REF_LIBRE"] for e in erp.ledger("BAP-1")] == ["BAP-1"]
    assert erp.ledger("BAP") == []
    assert erp.ledger("BAP-%") == []
    assert erp.ledger("BAP-2") == []


def test_journal_is_refused_before_the_day_is_closed_and_complete_after(erp: Erp) -> None:
    today = erp.http.get("/api/societe").json()["JOUR_COMPTABLE"]
    day = f"{today[:4]}-{today[4:6]}-{today[6:]}"
    book(erp, "A")
    erp.fault("B", "late_commit", 3600)
    with pytest.raises(httpx.RemoteProtocolError):
        book(erp, "B")
    assert erp.http.get(f"/api/journal/{day}").status_code == 409

    assert erp.close_day().isoformat() == day
    journal = erp.http.get(f"/api/journal/{day}").json()["LIGNES"]
    assert [e["REF_LIBRE"] for e in journal] == ["A", "B"]
    assert {e["JOUR"] for e in journal} == {today}

    book(erp, "C")  # received after the closing: belongs to the next day
    assert erp.http.get(f"/api/journal/{day}").json()["LIGNES"] == journal
    following = erp.close_day()
    assert following.isoformat() > day
    later = erp.http.get(f"/api/journal/{following}").json()["LIGNES"]
    assert [e["REF_LIBRE"] for e in later] == ["C"]


def test_killed_service_keeps_committed_entries_and_performs_pending_late_commits(
    erp: Erp,
) -> None:
    kept = book(erp, "A")
    erp.fault("B", "late_commit", 5)  # must outlast the restart, also on a busy machine
    with pytest.raises(httpx.RemoteProtocolError):
        book(erp, "B")
    erp.kill()
    erp.start()

    assert [e["NO_ECR"] for e in erp.ledger("A")] == [kept]
    assert erp.ledger("B") == []
    deadline = time.monotonic() + 10
    while not erp.ledger("B") and time.monotonic() < deadline:
        time.sleep(0.1)
    assert len(erp.ledger("B")) == 1


def test_reset_empties_the_books_and_pending_commits(erp: Erp) -> None:
    book(erp, "A")
    erp.fault("B", "late_commit", 0.2)
    with pytest.raises(httpx.RemoteProtocolError):
        book(erp, "B")
    erp.http.post("/admin/reset").raise_for_status()
    time.sleep(0.5)
    assert erp.ledger("A") == erp.ledger("B") == []


def test_audit_lists_every_request_and_commit_with_time(erp: Erp) -> None:
    number = book(erp, "A")
    events = erp.http.get("/admin/audit").json()["EVENTS"]
    assert erp.requests("POST", "/api/ecritures") == 1
    assert [(e["reference"], e["entry"]) for e in events if e["event"] == "commit"] == [
        ("A", number)
    ]
    assert all(e["at"] for e in events)


def test_admin_endpoints_are_off_unless_enabled(tmp_path: Path) -> None:
    server = Erp(tmp_path, BAP_ERP_ADMIN="0")
    server.start()
    try:
        for path in ("/admin/faults", "/admin/load", "/admin/reset", "/admin/close-day"):
            assert server.http.post(path, json={}).status_code == 404
        assert server.http.get("/admin/audit").status_code == 404
    finally:
        server.kill()
        server.http.close()


def test_foreign_host_name_is_refused(erp: Erp) -> None:
    assert erp.http.get("/healthz", headers={"host": "evil.example"}).status_code == 400


def test_the_first_accounting_day_is_the_day_in_paris(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class AfterMidnightInParis(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> "AfterMidnightInParis":
            return cls(2026, 12, 27, 23, 30, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(store, "datetime", AfterMidnightInParis)
    books = store.Store(tmp_path / "erp.sqlite3")
    try:
        assert books.current_day() == "20261228"
    finally:
        books.close()
