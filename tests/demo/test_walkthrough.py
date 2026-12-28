"""The walkthrough's reading of the ERP's audit trail, and where its counts come from."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from bap.demo import walkthrough
from bap.demo.walkthrough import Audit, Recording, Run, System, WalkEntry

START = datetime(2026, 1, 1, tzinfo=UTC)


def _audit(seconds: float, event: str, method: str | None = None) -> Audit:
    path = "/api/ecritures" if method else None
    return Audit(at=START + timedelta(seconds=seconds), event=event, method=method, path=path)


def test_steps_tell_a_booking_that_came_after_the_look() -> None:
    steps = walkthrough.steps_of(
        [
            _audit(0, "request", "POST"),
            _audit(0, "fault"),
            _audit(0.5, "request", "GET"),
            _audit(1, "request", "GET"),
            _audit(1.5, "request", "POST"),
            _audit(1.5, "commit"),
            _audit(8, "commit"),
            _audit(9, "request", "GET"),
        ]
    )

    assert [(s.at, s.by_erp, s.times, s.text) for s in steps] == [
        (0.0, False, 1, "Sends the invoice to the ERP. No answer comes back."),
        (0.5, False, 2, "Looks in the ERP for the invoice: finds nothing."),
        (
            1.5,
            False,
            1,
            "Sends the invoice to the ERP again."
            " The ERP books it and answers with an entry number.",
        ),
        (8.0, True, 1, "The ERP books the request it did not answer."),
        (9.0, False, 1, "Looks in the ERP for the invoice: finds 2 entries."),
    ]


def test_a_question_stands_where_it_was_asked() -> None:
    steps = walkthrough.steps_of(
        [_audit(0, "request", "POST"), _audit(0, "fault"), _audit(8, "commit")],
        (6.04, "not found"),
    )

    assert [s.at for s in steps] == [0.0, 6.0, 8.0]
    assert steps[1].text == "Asks a person: not found."


def _matrix(path: Path, doubled: int) -> Path:
    def system(duplicate: int) -> dict[str, object]:
        cell = {"cell": "single/x/late_beyond", "runs": 40, "duplicate": duplicate}
        skipped = {"cell": "single/y/late_beyond", "not_applicable": "cannot happen"}
        totals = {"runs": 900, "duplicate": duplicate, "unresolved": 5}
        return {"totals": totals, "cells": [cell, skipped]}

    body = {
        "generated_at": "2026-01-02T00:00:00+00:00",
        "git_commit": "abcdef0123",
        "systems": {
            System.RETRY: system(doubled),
            System.SEARCH: system(3),
            System.OURS: system(0),
        },
    }
    path.write_text(json.dumps(body))
    return path


def test_counts_are_those_of_the_matrix_file(tmp_path: Path) -> None:
    ledger = (WalkEntry(number="EC1", invoice="FA-1", total=1, currency="EUR"),)
    recording = Recording(
        commit="0" * 40,
        recorded_at=START,
        promised_s=2,
        booked_after_s=8,
        runs=tuple(Run(system=s, steps=(), ledger=ledger, asked=None) for s in System),
    )

    for doubled in (7, 11):
        shown = walkthrough.view(recording, _matrix(tmp_path / "matrix.json", doubled))

        assert f"{doubled} of 900 runs" in shown.columns[0].matrix
        assert f"and in {doubled} of 40 with this late booking" in shown.columns[0].matrix
        assert "booked later than promised 3 of 40" in shown.search
        assert "abcdef0" in shown.counted
        assert len(walkthrough.markdown(shown).splitlines()) <= 25
