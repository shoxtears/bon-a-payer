"""The recorded steps, except that a run with a rival invoice gets the real checks."""

from datetime import date
from pathlib import Path

from temporalio import activity

from bap.contracts import CheckResult, CheckStatus, InvoiceReading, OrderLink, Records
from bap.match import run_checks
from bap.workflow.probes import Probe, no_probe
from bap.workflow.steps import RecordedSteps


def check_for_real(directory: Path, document: str, ask_about: str = "") -> None:
    """``ask_about`` names a check that fails anyway, so that a person is asked."""
    (directory / f"{document}.live").write_text(ask_about)


class ChaosSteps(RecordedSteps):
    """``probe`` is reached when ``prepare`` has its checks and has not reserved yet."""

    def __init__(self, directory: Path, probe: Probe = no_probe) -> None:
        super().__init__(directory)
        self.probe = probe

    async def run_checks(
        self,
        document: str,
        reading: InvoiceReading,
        records: Records,
        received_on: date,
        link: OrderLink | None,
    ) -> tuple[CheckResult, ...]:
        live = self.directory / f"{document}.live"
        if not live.exists():
            checks = await super().run_checks(document, reading, records, received_on, link)
        else:
            checks = _real(live.read_text(), reading, records, received_on, link)
        if activity.in_activity() and activity.info().activity_type == "prepare":
            await self.probe("prepare:between")
        return checks


def _real(
    ask_about: str,
    reading: InvoiceReading,
    records: Records,
    received_on: date,
    link: OrderLink | None,
) -> tuple[CheckResult, ...]:
    return tuple(
        r.model_copy(update={"status": CheckStatus.FAILED}) if r.name == ask_about else r
        for r in run_checks(reading, records, received_on, link)
    )
