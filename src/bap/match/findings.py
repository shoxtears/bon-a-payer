"""What one check saw, and the result that follows from it."""

from bap.contracts import CheckName, CheckResult, CheckStatus


class Findings:
    def __init__(self, name: CheckName) -> None:
        self.name = name
        self._failed: list[str] = []
        self._missing: list[str] = []
        self._held: list[str] = []
        self._fields: dict[str, None] = {}

    def look(self, *paths: str) -> None:
        self._fields.update(dict.fromkeys(paths))

    def fail(self, note: str) -> None:
        self._failed.append(note)

    def miss(self, note: str) -> None:
        self._missing.append(note)

    def hold(self, note: str) -> None:
        self._held.append(note)

    def not_applicable(self, note: str) -> CheckResult:
        return CheckResult(name=self.name, status=CheckStatus.NOT_APPLICABLE, reason=note)

    def result(self, confirmed: str) -> CheckResult:
        """``failed`` wins over ``missing``; ``confirmed`` is the text if nothing was noted."""
        if self._failed:
            status, notes = CheckStatus.FAILED, self._failed
        elif self._missing:
            status, notes = CheckStatus.MISSING, self._missing
        else:
            status, notes = CheckStatus.CONFIRMED, self._held or [confirmed]
        reason = "; ".join(dict.fromkeys(notes))
        return CheckResult(name=self.name, status=status, reason=reason, fields=tuple(self._fields))
