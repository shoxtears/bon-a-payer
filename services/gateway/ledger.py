"""Reservations and spend in one SQLite file that several gateway processes may share."""

import logging
import os
import sqlite3
from collections.abc import Generator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

log = logging.getLogger("gateway")

SCHEMA = """
CREATE TABLE IF NOT EXISTS reservations (
    id INTEGER PRIMARY KEY,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    pid INTEGER NOT NULL,
    model TEXT NOT NULL,
    label TEXT NOT NULL,
    reserved INTEGER NOT NULL,
    settled INTEGER,
    state TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'settled', 'unknown')),
    overrun INTEGER NOT NULL DEFAULT 0,
    batch_id TEXT,
    custom_id TEXT
)
"""


@dataclass(frozen=True)
class Item:
    model: str
    nano: int
    custom_id: str | None = None


class OverBudget(Exception):
    pass


def usd(nano: int) -> str:
    return f"{Decimal(nano).scaleb(-9).normalize():f}"


class Ledger:
    def __init__(self, path: Path, cap_usd: int) -> None:
        self.path = path
        self.cap = cap_usd * 10**9
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._transaction() as db:
            db.execute(SCHEMA)
            # A process that died cannot settle what it had sent. An open batch is different:
            # any process settles it when its results are fetched.
            open_rows = db.execute(
                "SELECT DISTINCT pid FROM reservations WHERE state = 'open' AND batch_id IS NULL"
            ).fetchall()
            for (pid,) in open_rows:
                if not _alive(pid):
                    db.execute(
                        "UPDATE reservations SET state = 'unknown' "
                        "WHERE state = 'open' AND batch_id IS NULL AND pid = ?",
                        (pid,),
                    )

    @contextmanager
    def _transaction(self) -> Generator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, timeout=30, isolation_level=None)) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    def reserve(self, label: str, items: Sequence[Item]) -> list[int]:
        """Record the worst case of every item, or nothing if together they cross the cap."""
        total = sum(item.nano for item in items)
        with self._transaction() as db:
            (used,) = db.execute(
                "SELECT COALESCE(SUM(COALESCE(settled, reserved)), 0) FROM reservations"
            ).fetchone()
            if used + total > self.cap:
                raise OverBudget(
                    f"this call can cost {usd(total)} USD; {usd(used)} of {usd(self.cap)} USD "
                    "are spent or reserved"
                )
            rows: list[int] = []
            for item in items:
                cursor = db.execute(
                    "INSERT INTO reservations (pid, model, label, reserved, custom_id) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (os.getpid(), item.model, label, item.nano, item.custom_id),
                )
                rows.append(cursor.lastrowid or 0)
            return rows

    def settle(self, row: int, nano: int) -> None:
        with self._transaction() as db:
            found = db.execute(
                "SELECT reserved FROM reservations WHERE id = ? AND state != 'settled'", (row,)
            ).fetchone()
            if found is None:
                return
            overrun = nano > found[0]
            if overrun:
                log.error(
                    "cost of %s USD exceeds the reservation of %s USD (row %d)",
                    usd(nano),
                    usd(found[0]),
                    row,
                )
            db.execute(
                "UPDATE reservations SET state = 'settled', settled = ?, overrun = ? WHERE id = ?",
                (nano, overrun, row),
            )

    def keep(self, rows: Sequence[int]) -> None:
        """The outcome is unknown, so the reservation counts as spent."""
        with self._transaction() as db:
            db.executemany(
                "UPDATE reservations SET state = 'unknown' WHERE id = ? AND state = 'open'",
                [(row,) for row in rows],
            )

    def attach_batch(self, rows: Sequence[int], batch_id: str) -> None:
        with self._transaction() as db:
            db.executemany(
                "UPDATE reservations SET batch_id = ? WHERE id = ?",
                [(batch_id, row) for row in rows],
            )

    def unsettled_lines(self, batch_id: str) -> dict[str, tuple[int, str]]:
        """``custom_id`` to row and model."""
        with self._transaction() as db:
            found = db.execute(
                "SELECT custom_id, id, model FROM reservations "
                "WHERE batch_id = ? AND state != 'settled'",
                (batch_id,),
            ).fetchall()
        return {custom_id: (row, model) for custom_id, row, model in found}

    def spend(self) -> dict[str, object]:
        sums = "COALESCE(SUM(settled), 0), COALESCE(SUM(IIF(settled IS NULL, reserved, 0)), 0)"
        with self._transaction() as db:
            settled, reserved, overruns = db.execute(
                f"SELECT {sums}, COALESCE(SUM(overrun), 0) FROM reservations"  # noqa: S608
            ).fetchone()
            groups = {
                name: {
                    key: {"settled_usd": usd(done), "reserved_usd": usd(held)}
                    for key, done, held in db.execute(
                        f"SELECT {column}, {sums} FROM reservations GROUP BY {column}"  # noqa: S608
                    )
                }
                for name, column in (("by_model", "model"), ("by_label", "label"))
            }
        return {
            "cap_usd": usd(self.cap),
            "settled_usd": usd(settled),
            "reserved_usd": usd(reserved),
            "remaining_usd": usd(self.cap - settled - reserved),
            "overruns": overruns,
            **groups,
        }


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
