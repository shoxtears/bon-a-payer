"""What ``fixtures/demo`` holds: generated invoices, the books behind them, recorded answers."""

from datetime import date
from enum import StrEnum
from pathlib import Path

from pydantic import TypeAdapter

from bap.contracts import Model, Records

FIXTURES = Path("fixtures/demo")


class Group(StrEnum):
    ALONE = "alone"
    """Posted without a person."""
    WAITS = "waits"
    REPEATED = "repeated"
    """A second file of an invoice that is already posted."""
    HIDDEN = "hidden_instruction"
    SPARE = "spare"
    """Kept back for the crash during posting."""


class DemoInvoice(Model):
    file: str
    group: Group
    seed: int
    """Of the invoice in the dev set."""
    received_on: date
    shows: str
    """What this invoice is there to show."""
    reference: str | None = None
    """Under which it will be posted. Given for the spares."""


class Manifest(Model):
    note: str
    invoices: tuple[DemoInvoice, ...]


_WORLDS = TypeAdapter(tuple[Records, ...])


def manifest(folder: Path = FIXTURES) -> Manifest:
    return Manifest.model_validate_json((folder / "manifest.json").read_bytes())


def worlds(folder: Path = FIXTURES) -> tuple[Records, ...]:
    """The books behind the invoices, one world for each supplier."""
    return _WORLDS.validate_json((folder / "worlds.json").read_bytes())


def content(invoice: DemoInvoice, folder: Path = FIXTURES) -> bytes:
    return (folder / "invoices" / invoice.file).read_bytes()
