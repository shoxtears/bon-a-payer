"""What is open now, read from the database at each export, so it is right after a restart.

The API exports them: there is one of it, and the workers may be several.
"""

from collections.abc import Iterable

import psycopg

from bap import telemetry
from bap.contracts import Mode, PostingState
from bap.workflow import worker
from services.api import models, views
from services.api.context import Context

_OPEN = (PostingState.READY, PostingState.DISPATCHED, PostingState.UNRESOLVED)
_WAITING = (models.Phase.AWAITING_REVIEW, models.Phase.UNRESOLVED)


def _rows(dsn: str, query: str) -> list[tuple[object, ...]]:
    with psycopg.connect(dsn, connect_timeout=3) as connection:
        connection.execute("SET statement_timeout = 3000")
        return connection.execute(query.encode()).fetchall()


def readings(context: Context) -> dict[str, tuple[str, str, telemetry.Read]]:
    """Name to unit, description and reader."""
    dsn = context.database.dsn

    def postings() -> Iterable[tuple[dict[str, str], float]]:
        query = "SELECT state, count(*) FROM postings GROUP BY state"
        found = {str(state): float(str(count)) for state, count in _rows(dsn, query)}
        return [({"state": s.value}, found.get(s.value, 0.0)) for s in _OPEN]

    def unresolved_age() -> Iterable[tuple[dict[str, str], float]]:
        """Sent, or maybe sent, and not settled: counted from the dispatch."""
        query = (
            "SELECT coalesce(EXTRACT(EPOCH FROM now() - min(coalesce(dispatched_at,"
            " updated_at))), 0) FROM postings WHERE state IN ('dispatched', 'unresolved')"
        )
        return [({}, float(str(_rows(dsn, query)[0][0])))]

    def waiting() -> Iterable[tuple[dict[str, str], float]]:
        found = views.waiting(dsn, context.prefix)
        return [({"phase": p.value}, float(found.get(p.value, (0, 0))[0])) for p in _WAITING]

    def waiting_age() -> Iterable[tuple[dict[str, str], float]]:
        found = views.waiting(dsn, context.prefix)
        return [({"phase": p.value}, found.get(p.value, (0, 0.0))[1]) for p in _WAITING]

    def mode() -> Iterable[tuple[dict[str, str], float]]:
        current = str(_rows(dsn, "SELECT mode FROM settings")[0][0])
        return [({"mode": m.value}, float(m.value == current)) for m in Mode]

    def kill_switch() -> Iterable[tuple[dict[str, str], float]]:
        return [({}, float(bool(_rows(dsn, "SELECT kill_switch FROM settings")[0][0])))]

    def certificate() -> Iterable[tuple[dict[str, str], float]]:
        """The stop of the dial in force has a threshold certified for this software."""
        alpha = _rows(dsn, "SELECT dial_alpha FROM settings")[0][0]
        certified = worker.certification(context.calibration, worker.installed()).certificates
        valid = any(c.stop.alpha == alpha and c.threshold is not None for c in certified)
        return [({}, float(valid))]

    return {
        "bap.postings.open": ("", "Posting rows that are not settled, by state", postings),
        "bap.postings.unresolved.age": (
            "s",
            "Age of the oldest sent and unsettled",
            unresolved_age,
        ),
        "bap.invoices.waiting": ("", "Invoices that wait for a person", waiting),
        "bap.invoices.waiting.age": ("s", "How long the oldest has waited", waiting_age),
        "bap.mode": ("", "1 for the mode in force", mode),
        "bap.kill_switch": ("", "1 when the kill switch is on", kill_switch),
        "bap.certificate.valid": ("", "1 when the dial's stop is certified", certificate),
    }


def watch(context: Context) -> None:
    for name, (unit, description, read) in readings(context).items():
        telemetry.gauge(name, unit, description, read)
