"""The ERP's SQLite file: the books, the entries, late commits, faults, days and the audit trail."""

import sqlite3
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from services.erp import shapes

SCHEMA = """
CREATE TABLE IF NOT EXISTS books (kind TEXT, key TEXT, doc TEXT);
CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, reference TEXT, supplier TEXT, doc TEXT);
CREATE TABLE IF NOT EXISTS pending (id INTEGER PRIMARY KEY, due REAL, doc TEXT);
CREATE TABLE IF NOT EXISTS faults (
    id INTEGER PRIMARY KEY, reference TEXT, kind TEXT, delay REAL);
CREATE TABLE IF NOT EXISTS days (day TEXT PRIMARY KEY, closed_at TEXT);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, at TEXT, event TEXT, method TEXT, path TEXT,
    reference TEXT, entry TEXT, fault TEXT);
"""


# The books are a French company's: a day of them begins at midnight there.
ZONE = ZoneInfo("Europe/Paris")


def _day(value: date) -> str:
    return value.strftime("%Y%m%d")


def _bare(number: str) -> str:
    return "".join(c for c in number.upper() if c.isalnum())


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Store:
    def __init__(self, path: Path, *, read_only: bool = False) -> None:
        if read_only:
            target = f"{path.resolve().as_uri()}?mode=ro"
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            target = path.resolve().as_uri()
        # The default rollback journal with synchronous=FULL keeps every commit across SIGKILL.
        self.db = sqlite3.connect(target, uri=True, isolation_level=None)
        self.db.create_function("bare", 1, _bare, deterministic=True)
        if not read_only:
            self.db.executescript(SCHEMA)
            self._open_first_day()

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def _transaction(self) -> Generator[None]:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def reset(self) -> None:
        with self._transaction():
            for table in ("books", "entries", "pending", "faults", "days", "audit"):
                self.db.execute(f"DELETE FROM {table}")  # noqa: S608 (fixed names)
            self._open_first_day()

    # --- books --------------------------------------------------------------------------------

    def load(self, world: shapes.World) -> None:
        """Add a world to the books. The company that owns them is replaced."""
        rows: list[tuple[str, str, shapes.Row]] = [("societe", "", world.SOCIETE)]
        rows += [("tiers", s.CODE_FRS, s) for s in world.TIERS]
        rows += [("articles", a.CODE_FRS, a) for a in world.ARTICLES]
        rows += [("commandes", o.CODE_FRS, o) for o in world.COMMANDES]
        rows += [("receptions", r.NO_CDE, r) for r in world.RECEPTIONS]
        rows += [("factures", i.CODE_FRS, i) for i in world.FACTURES]
        with self._transaction():
            self.db.execute("DELETE FROM books WHERE kind = 'societe'")
            self.db.executemany(
                "INSERT INTO books VALUES (?, ?, ?)",
                [(kind, key, row.model_dump_json()) for kind, key, row in rows],
            )

    def company(self) -> shapes.Company | None:
        docs = self._books("societe", "")
        return shapes.Company.model_validate_json(docs[0]) if docs else None

    def supplier(self, code: str) -> shapes.Supplier | None:
        docs = self._books("tiers", code)
        return shapes.Supplier.model_validate_json(docs[0]) if docs else None

    def suppliers(self) -> list[shapes.Supplier]:
        """One row per code, the first loaded, as ``supplier`` answers."""
        query = "SELECT doc FROM books WHERE kind = 'tiers' ORDER BY rowid"
        found: dict[str, shapes.Supplier] = {}
        for (doc,) in self.db.execute(query):
            supplier = shapes.Supplier.model_validate_json(doc)
            found.setdefault(supplier.CODE_FRS, supplier)
        return list(found.values())

    def articles(self, supplier: str) -> list[shapes.Article]:
        return [shapes.Article.model_validate_json(d) for d in self._books("articles", supplier)]

    def orders(self, supplier: str) -> list[shapes.Order]:
        return [shapes.Order.model_validate_json(d) for d in self._books("commandes", supplier)]

    def order(self, number: str) -> shapes.Order | None:
        """Letters and digits decide: "BC 2026 0001" finds BC-2026-0001. An exact match wins."""
        found = self.db.execute(
            "SELECT doc FROM books WHERE kind = 'commandes'"
            " AND bare(json_extract(doc, '$.NO_CDE')) = bare(?1) AND bare(?1) != ''"
            " ORDER BY json_extract(doc, '$.NO_CDE') != ?1, rowid",
            (number,),
        ).fetchone()
        return shapes.Order.model_validate_json(found[0]) if found else None

    def receipts(self, order: str) -> list[shapes.Receipt]:
        return [shapes.Receipt.model_validate_json(d) for d in self._books("receptions", order)]

    def invoices(self, supplier: str) -> list[shapes.Invoice]:
        """Loaded invoices, then the ones booked here."""
        loaded = [shapes.Invoice.model_validate_json(d) for d in self._books("factures", supplier)]
        booked = [
            shapes.Invoice(
                NO_FACT=e.NO_FACT,
                CODE_FRS=e.CODE_FRS,
                DT_FACT=e.DT_FACT,
                MT_TTC=e.MT_TTC,
                LIGNES=e.LIGNES,
            )
            for e in self._entries("supplier = ?", supplier)
        ]
        return loaded + booked

    def _books(self, kind: str, key: str) -> list[str]:
        query = "SELECT doc FROM books WHERE kind = ? AND key = ? ORDER BY rowid"
        return [doc for (doc,) in self.db.execute(query, (kind, key))]

    # --- entries ------------------------------------------------------------------------------

    def book(self, booking: shapes.Booking) -> str:
        with self._transaction():
            return self._book(booking)

    def book_later(self, booking: shapes.Booking, delay: float) -> None:
        self.db.execute(
            "INSERT INTO pending (due, doc) VALUES (?, ?)",
            (time.time() + delay, booking.model_dump_json()),
        )

    def book_due(self) -> None:
        now = time.time()
        # Look before locking: this runs many times a second.
        if self.db.execute("SELECT 1 FROM pending WHERE due <= ?", (now,)).fetchone():
            with self._transaction():
                self._book_pending(now)

    def search(self, reference: str) -> list[shapes.Entry]:
        return self._entries("reference = ?", reference)

    def journal(self, day: date) -> list[shapes.Entry] | None:
        """The day's entries, or None while the day is not closed."""
        closed = "SELECT 1 FROM days WHERE day = ? AND closed_at IS NOT NULL"
        if not self.db.execute(closed, (_day(day),)).fetchone():
            return None
        return self._entries("day = ?", _day(day))

    def current_day(self) -> str:
        return self.db.execute("SELECT day FROM days WHERE closed_at IS NULL").fetchone()[0]

    def close_day(self) -> str:
        """Book everything still pending into the current day, close it and open the next."""
        with self._transaction():
            day = self.current_day()
            self._book_pending(float("inf"))
            self.db.execute("UPDATE days SET closed_at = ? WHERE day = ?", (_now(), day))
            following = date.fromisoformat(day) + timedelta(days=1)
            self.db.execute("INSERT INTO days (day) VALUES (?)", (_day(following),))
        return day

    def _open_first_day(self) -> None:
        self.db.execute(
            "INSERT INTO days (day) SELECT ? WHERE NOT EXISTS (SELECT 1 FROM days)",
            (_day(datetime.now(ZONE).date()),),
        )

    def _book_pending(self, due_by: float) -> None:
        query = "SELECT id, doc FROM pending WHERE due <= ? ORDER BY id"
        for row, doc in self.db.execute(query, (due_by,)).fetchall():
            self._book(shapes.Booking.model_validate_json(doc))
            self.db.execute("DELETE FROM pending WHERE id = ?", (row,))

    def _book(self, booking: shapes.Booking) -> str:
        cursor = self.db.execute(
            "INSERT INTO entries (day, reference, supplier, doc) VALUES (?, ?, ?, ?)",
            (self.current_day(), booking.REF_LIBRE, booking.CODE_FRS, booking.model_dump_json()),
        )
        number = f"EC{cursor.lastrowid:08d}"
        self.audit("commit", reference=booking.REF_LIBRE, entry=number)
        return number

    def _entries(self, condition: str, value: str) -> list[shapes.Entry]:
        query = f"SELECT id, day, doc FROM entries WHERE {condition} ORDER BY id"  # noqa: S608
        return [
            shapes.Entry(
                **shapes.Booking.model_validate_json(doc).model_dump(),
                NO_ECR=f"EC{row:08d}",
                JOUR=day,
            )
            for row, day, doc in self.db.execute(query, (value,))
        ]

    # --- faults and audit ---------------------------------------------------------------------

    def queue_fault(self, reference: str, kind: str, delay: float | None) -> None:
        self.db.execute(
            "INSERT INTO faults (reference, kind, delay) VALUES (?, ?, ?)", (reference, kind, delay)
        )

    def take_fault(self, reference: str) -> tuple[str, float | None]:
        """The oldest fault queued for this reference, which is then used up."""
        with self._transaction():
            found = self.db.execute(
                "SELECT id, kind, delay FROM faults WHERE reference = ? ORDER BY id", (reference,)
            ).fetchone()
            if found is None:
                return "none", None
            row, kind, delay = found
            self.db.execute("DELETE FROM faults WHERE id = ?", (row,))
            self.audit("fault", reference=reference, fault=kind)
        return kind, delay

    def audit(
        self,
        event: str,
        *,
        method: str | None = None,
        path: str | None = None,
        reference: str | None = None,
        entry: str | None = None,
        fault: str | None = None,
    ) -> None:
        self.db.execute(
            "INSERT INTO audit (at, event, method, path, reference, entry, fault)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_now(), event, method, path, reference, entry, fault),
        )

    def audit_events(self) -> list[dict[str, str | None]]:
        keys = ("at", "event", "method", "path", "reference", "entry", "fault")
        query = "SELECT at, event, method, path, reference, entry, fault FROM audit ORDER BY id"
        return [dict(zip(keys, row, strict=True)) for row in self.db.execute(query)]
