"""Kinds of problem that only the principle R10 catches."""

import random
from decimal import Decimal

from bap.contracts import Adjustment, AdjustmentKind, Field, History, InvoiceDoc
from bap.foundry.amounts import CENT, num
from bap.foundry.corrupt import change, change_amounts, charges, document, new_number
from bap.foundry.kinds import CREDIT_NOTE_TITLE, PENALTY_LABELS, HeldOut


def _credit_note(history: History, rng: random.Random) -> History:
    """A credit note that would be posted as an invoice: the supplier owes us this amount."""
    number = new_number(rng, history)
    digits = "".join(c for c in number if c.isdigit())[-4:]
    update = {"number": Field[str](value=f"AV-2026-{digits}")}
    result = change(history, lambda d: d.model_copy(update=update))
    return result.model_copy(update={"tags": (*result.tags, f"title:{CREDIT_NOTE_TITLE}")})


def _late_penalty(history: History, rng: random.Random) -> History:
    """A late penalty nobody agreed to, small enough to pass as an extra charge."""
    room = Decimal("25.00") - charges(document(history))
    label = Field[str](value=rng.choice(PENALTY_LABELS))

    def edit(doc: InvoiceDoc) -> InvoiceDoc:
        kept = doc.adjustments
        if room < 5:  # the penalty takes the place of the other charges
            kept = tuple(a for a in kept if a.kind is not AdjustmentKind.CHARGE)
        penalty = Adjustment(
            kind=AdjustmentKind.CHARGE,
            label=label,
            amount=num(amount),
            vat_rate=doc.lines[0].vat_rate,
        )
        return doc.model_copy(update={"adjustments": (*kept, penalty)})

    amount = rng.randint(500, int((room if room >= 5 else Decimal(25)) / CENT)) * CENT
    return change_amounts(history, edit)


def apply(kind: HeldOut, history: History, rng: random.Random) -> History:
    """A clean history, changed so that only R10 holds it."""
    operator = {HeldOut.CREDIT_NOTE: _credit_note, HeldOut.LATE_PENALTY: _late_penalty}[kind]
    return operator(history, rng)
