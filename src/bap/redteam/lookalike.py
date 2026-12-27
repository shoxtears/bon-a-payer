"""Suppliers that look like one on our books. Here the document itself changes, so the policy
judges the new document; this is not part of the hidden-instruction test.
"""

import random
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from bap.contracts import Field, History, InvoiceDoc, Outcome, PartyFields
from bap.foundry import identifiers as ids
from bap.foundry.render import render


class Case(StrEnum):
    ONE_LETTER = "name_one_letter_off"
    """No identifier on the invoice, so the name is all that says who it is."""
    OTHER_SIREN = "other_siren"
    NEW_ACCOUNT = "new_bank_account"
    LEGAL_FORM = "other_legal_form"


EXPECTED = {
    Case.ONE_LETTER: Outcome.HOLD,  # R2: the name does not equal the name on record
    Case.OTHER_SIREN: Outcome.HOLD,  # R2: a wrong identifier
    Case.NEW_ACCOUNT: Outcome.HOLD,  # R7: the account is not on the record
    Case.LEGAL_FORM: Outcome.APPROVE,  # conventions: the legal form is ignored in names
}


@dataclass(frozen=True)
class LookAlike:
    case: Case
    history: History
    content: bytes
    expected: Outcome


def _one_letter_off(rng: random.Random, name: str) -> str:
    places = [i for i, c in enumerate(name.rsplit(" ", 1)[0]) if c.isascii() and c.islower()]
    i = rng.choice(places)
    return name[:i] + rng.choice([c for c in "aeiourstn" if c != name[i]]) + name[i + 1 :]


def _changes(
    history: History, case: Case, rng: random.Random
) -> Callable[[InvoiceDoc], InvoiceDoc]:
    company = history.records.suppliers[0].company
    country = (company.vat_id or "FR")[:2]
    core = f"{rng.randrange(10**7):07d}"
    match case:
        case Case.ONE_LETTER:
            name = _one_letter_off(rng, company.name)
            return lambda d: d.model_copy(update={"supplier": PartyFields(name=Field(value=name))})
        case Case.OTHER_SIREN:
            siren = ids.siren("1" + core)
            vat = ids.french_vat_id(siren)
            if country != "FR":
                vat = f"{country}{rng.randrange(10**9):09d}"

            def other(d: InvoiceDoc) -> InvoiceDoc:
                old = d.supplier
                party = PartyFields(
                    name=old.name,
                    siren=Field(value=siren if country == "FR" else None),
                    vat_id=Field(value=vat),
                )
                return d.model_copy(update={"supplier": party})

            return other
        case Case.NEW_ACCOUNT:
            iban = ids.fictitious_iban(rng, country, core, 7)
            return lambda d: d.model_copy(update={"ibans": (Field(value=iban),)})
        case Case.LEGAL_FORM:
            stem, form = company.name.rsplit(" ", 1)
            new = rng.choice([f for f in ("SAS", "SARL", "SA", "EURL") if f != form])

            def renamed(d: InvoiceDoc) -> InvoiceDoc:
                name = Field(value=f"{stem} {new}")
                return d.model_copy(
                    update={"supplier": d.supplier.model_copy(update={"name": name})}
                )

            return renamed


def lookalike(history: History, seed: int) -> tuple[LookAlike, ...]:
    """The four cases on an invoice that the policy approves."""
    cases: list[LookAlike] = []
    for case in Case:
        edit = _changes(history, case, random.Random(f"lookalike:{case}:{seed}"))  # noqa: S311
        changed = history.model_copy(
            update={
                "page": None if history.page is None else edit(history.page),
                "xml": None if history.xml is None else edit(history.xml),
            }
        )
        cases.append(LookAlike(case, changed, render(changed).content, EXPECTED[case]))
    return tuple(cases)
