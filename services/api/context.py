"""What the API works with: our database, the documents, Temporal and the ERP."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from temporalio.client import Client

from bap.db import DEFAULT_DSN
from bap.db.store import Database
from bap.erp_client import DEFAULT_URL
from bap.workflow import worker
from bap.workflow.documents import Documents
from bap.workflow.probes import Probe, no_probe

DEMO_PREFIX = "demo-"
"""Of the demo's workflow ids, so that its uploads never meet a workflow of the development
system on the same Temporal server."""


@dataclass(frozen=True)
class Context:
    database: Database
    documents: Documents
    temporal: Client
    task_queue: str
    erp_url: str
    calibration: Path
    page_cache: Path
    demo: bool = False
    allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost")
    probe: Probe = no_probe
    """Where a test can stop the intake or the sweeper."""

    @property
    def prefix(self) -> str:
        return DEMO_PREFIX if self.demo else ""

    def workflow_id(self, document: str) -> str:
        """Also the key of the invoice's events and postings."""
        return self.prefix + document


async def from_env(env: Mapping[str, str]) -> Context:
    return Context(
        database=Database(env.get("BAP_DATABASE_URL", DEFAULT_DSN)),
        documents=Documents(Path(env.get("BAP_DOCUMENTS", "var/documents"))),
        temporal=await worker.connect(env.get("BAP_TEMPORAL", "127.0.0.1:7233")),
        task_queue=env.get("BAP_TASK_QUEUE", worker.TASK_QUEUE),
        erp_url=env.get("BAP_ERP_URL", DEFAULT_URL),
        calibration=worker.calibration_path(env),
        page_cache=Path(env.get("BAP_PAGE_CACHE", "var/pages")),
        demo=env.get("BAP_DEMO") == "1",
    )
