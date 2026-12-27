"""The verifier's verdicts on where values were put."""

from bap.contracts import BindingStatus, CheckName, CheckResult, InvoiceReading

from .findings import Findings
from .values import shown


def check_binding(reading: InvoiceReading) -> CheckResult:
    found = Findings(CheckName.BINDING)
    if reading.page is None:
        return found.not_applicable("The file has only XML, so no value was bound from a page")
    for binding in reading.bindings:
        found.look(binding.path)
        note = f"{shown(binding.path)}: the verifier reports {binding.status.value}"
        match binding.status:
            case BindingStatus.WRONG_FIELD | BindingStatus.CONFLICT:
                found.fail(note)
            case BindingStatus.NOT_FOUND:
                found.miss(note)
            case BindingStatus.OK:
                pass
    return found.result("The verifier disputes no value")
