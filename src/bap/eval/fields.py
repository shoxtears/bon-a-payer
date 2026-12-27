"""Comparing a page reading with what the page really shows, field by field."""

from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum

from bap.contracts import Field, InvoiceDoc, Model
from bap.match import normalise


class Outcome(StrEnum):
    CORRECT = "correct"
    WRONG = "wrong"
    MISSED = "missed"
    """The page shows it and the reading has nothing."""
    INVENTED = "invented"
    """The page shows nothing and the reading has a value."""
    ABSENT = "absent"
    """Correctly nothing."""


@dataclass(frozen=True)
class Score:
    fields: dict[str, Outcome]
    """By dotted path, such as ``lines.2.quantity`` or ``ibans.FR76…``."""
    all_relevant: bool
    """Every value that a check looks at is right, and no line is missing or added."""
    line_count_error: bool


def _value(field: Field[str] | Field[object]) -> str | None:
    return None if field.value is None else str(field.value)


def _key(name: str, value: object) -> object:
    """What two values are compared by: exactly, or by the policy's rules for names."""
    if value is None:
        return None
    if name.endswith("party.name"):
        return normalise.company_name(str(value))
    if name.endswith(("description", "label")):
        return normalise.description(str(value))
    return value


def _values(doc: InvoiceDoc) -> Iterator[tuple[str, str, object]]:
    """Path, comparison name and value of every field that is one value."""
    for name in ("number", "issue_date", "currency", "total_net", "total_vat", "total_gross"):
        yield name, name, getattr(doc, name).value
    for who, party in (("supplier", doc.supplier), ("buyer", doc.buyer)):
        yield f"{who}.name", "party.name", party.name.value
        for key in ("siren", "siret", "vat_id"):
            yield f"{who}.{key}", key, getattr(party, key).value
    for i, line in enumerate(doc.lines):
        for key in type(line).model_fields:
            yield f"lines.{i}.{key}", f"line.{key}", getattr(line, key).value
    for i, adjustment in enumerate(doc.adjustments):
        yield f"adjustments.{i}.kind", "adjustment.kind", adjustment.kind
        for key in ("label", "amount", "vat_rate"):
            yield f"adjustments.{i}.{key}", f"adjustment.{key}", getattr(adjustment, key).value
    for i, row in enumerate(doc.vat_table):
        for key in ("rate", "base", "tax"):
            yield f"vat_table.{i}.{key}", f"vat.{key}", getattr(row, key).value


def _sets(doc: InvoiceDoc) -> Iterator[tuple[str, str]]:
    for name, fields in (("order_references", doc.order_references), ("ibans", doc.ibans)):
        for field in fields:
            if (value := _value(field)) is not None:
                yield f"{name}.{value}", name


def _relevant(path: str, gold: InvoiceDoc) -> bool:
    """Units and labels are read by no check; a description only when there is no code."""
    parts = path.split(".")
    if parts[0] == "adjustments":
        return parts[-1] != "label"
    if parts[0] != "lines":
        return True
    index = int(parts[1])
    if parts[2] == "description":
        return index < len(gold.lines) and gold.lines[index].article.value is None
    return parts[2] != "unit"


def _outcome(truth: object, read: object) -> Outcome:
    if truth is None:
        return Outcome.ABSENT if read is None else Outcome.INVENTED
    if read is None:
        return Outcome.MISSED
    return Outcome.CORRECT if truth == read else Outcome.WRONG


def score(gold: InvoiceDoc, reading: InvoiceDoc) -> Score:
    """Rows of the tables are aligned by their order."""
    truth = {path: _key(name, value) for path, name, value in _values(gold)}
    read = {path: _key(name, value) for path, name, value in _values(reading)}
    truth |= {path: True for path, _ in _sets(gold)}
    read |= {path: True for path, _ in _sets(reading)}
    fields = {
        path: _outcome(truth.get(path), read.get(path)) for path in dict.fromkeys([*truth, *read])
    }
    line_count_error = len(gold.lines) != len(reading.lines)
    right = all(
        outcome in (Outcome.CORRECT, Outcome.ABSENT)
        for path, outcome in fields.items()
        if _relevant(path, gold)
    )
    return Score(fields, right and not line_count_error, line_count_error)


class Tally(Model):
    """How often each outcome occurred, by field name without row numbers."""

    counts: dict[str, dict[Outcome, int]]


def field_name(path: str) -> str:
    parts = path.split(".")
    if parts[0] in ("order_references", "ibans"):
        return parts[0]
    return ".".join("*" if part.isdigit() else part for part in parts)


def tally(scores: list[Score]) -> Tally:
    counts: dict[str, dict[Outcome, int]] = {}
    for item in scores:
        for path, outcome in item.fields.items():
            by_outcome = counts.setdefault(field_name(path), {})
            by_outcome[outcome] = by_outcome.get(outcome, 0) + 1
    return Tally(counts=counts)
