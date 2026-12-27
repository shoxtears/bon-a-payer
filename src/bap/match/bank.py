"""R7: the bank account is known."""

from datetime import date

from bap.contracts import BankAccount, CheckName, CheckResult

from .case import Case
from .findings import Findings
from .normalise import identifier
from .values import read_text, shown


def is_usable(account: BankAccount, day: date) -> bool:
    """Verified by us and valid on that day."""
    return (
        account.verified
        and account.valid_from <= day
        and (account.valid_to is None or day <= account.valid_to)
    )


def _refusal(records: list[BankAccount], day: date) -> str:
    if not records:
        return "is not on the supplier's record"
    states = [
        f"valid from {a.valid_from} to {a.valid_to or 'further notice'}"
        + ("" if a.verified else ", not verified")
        for a in records
    ]
    return f"is not usable on {day} ({'; '.join(states)})"


def check_bank_account(case: Case) -> CheckResult:
    found = Findings(CheckName.BANK_ACCOUNT)
    found.look("ibans")
    if not case.doc.ibans:
        found.miss("No bank account was read")
    for field in case.doc.ibans:
        iban = read_text(field, identifier)
        if iban is None:
            found.miss("A bank account was not read")
        elif case.supplier is None:
            found.miss(f"Account {shown(iban)} cannot be looked up, no supplier record was found")
        else:
            records = [a for a in case.supplier.accounts if identifier(a.iban) == iban]
            if any(is_usable(a, case.received_on) for a in records):
                found.hold(f"Account {shown(iban)} is verified and valid on {case.received_on}")
            else:
                found.fail(f"Account {shown(iban)} {_refusal(records, case.received_on)}")
    return found.result("The bank account is known")
