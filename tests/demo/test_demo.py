"""The demo's data, its routes, and the crash during a posting."""

import asyncio
import contextlib
import subprocess
import sys
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import anthropic
import httpx
import pytest
from psycopg import AsyncConnection, sql
from psycopg.conninfo import make_conninfo
from temporalio.client import Client
from temporalio.service import RPCError

from bap.db import DEFAULT_DSN as DSN
from bap.db.migrate import migrate
from bap.db.store import Database
from bap.demo import crash, files, seed
from bap.demo.database import create_database
from bap.eval import data
from bap.extract.router import Router
from bap.read.container import open_file
from bap.workflow.documents import Documents
from services.api import context as api_context
from services.api import intake, models, views
from services.api.app import create_app
from services.api.context import Context
from services.gateway.recordings import JSON_OBJECT, Recordings

sys.path.append(str(Path(__file__).parents[1] / "workflow"))
sys.path.append(str(Path(__file__).parents[1] / "erp"))
from erp_harness import Erp, environment, free_port
from workflow_harness import TEMPORAL, database_schema

from bap.workflow import worker

ROOT = Path(__file__).parents[2]
FIXTURES = ROOT / files.FIXTURES


@pytest.fixture(autouse=True)
def own_workflow_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests send the demo's files to the Temporal that a running demo uses. With the
    demo's ids they would end its workflows.
    """
    monkeypatch.setattr(api_context, "DEMO_PREFIX", f"test-demo-{time.time_ns()}-")


async def test_demo_routes_absent_without_flag(tmp_path: Path) -> None:
    async def paths(demo: bool) -> set[str]:
        context = Context(
            database=Database("unused"),
            documents=Documents(tmp_path),
            temporal=await Client.connect("127.0.0.1:1", lazy=True),
            task_queue="",
            erp_url="",
            calibration=tmp_path,
            page_cache=tmp_path,
            demo=demo,
        )
        return set(create_app(context).openapi()["paths"])

    added = await paths(True) - await paths(False)

    assert added == {
        "/api/demo/crash-during-posting",
        "/api/demo/reset",
        "/api/demo/walkthrough",
    }


@pytest.mark.services
async def test_a_second_reset_or_crash_is_refused_while_one_runs(
    tmp_path: Path, erp: Erp, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = asyncio.Event()

    async def slow_seed(context: Context) -> list[str]:
        await done.wait()
        return []

    user = {"X-User": "Claire"}
    async with database_schema() as database:
        await crash.prepare(database.dsn)
        context = Context(
            database=database,
            documents=Documents(tmp_path / "documents"),
            temporal=await worker.connect(TEMPORAL, identity="bap-test"),
            task_queue=f"nobody-{time.monotonic_ns()}",
            erp_url=erp.url,
            calibration=FIXTURES / "calibration.json",
            page_cache=tmp_path / "pages",
            demo=True,
        )
        await seed._set_up(context, FIXTURES)  # pyright: ignore[reportPrivateUsage]
        monkeypatch.setattr(seed, "seed", slow_seed)
        transport = httpx.ASGITransport(create_app(context))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as api:

            async def press(button: str) -> httpx.Response:
                return await api.post(f"/api/demo/{button}", headers=user)

            first, second = await asyncio.gather(press("reset"), press("reset"))
            seeding = await press("crash-during-posting")
            done.set()
            await asyncio.sleep(0.1)
            await seed._set_up(context, FIXTURES)  # pyright: ignore[reportPrivateUsage]
            crashed = await press("crash-during-posting")
            try:
                during = await press("reset")
                again = await press("crash-during-posting")
            finally:
                workflow_id = context.workflow_id(crashed.json()["id"])
                await context.temporal.get_workflow_handle(workflow_id).terminate("test over")

    assert sorted((first.status_code, second.status_code)) == [202, 409]
    assert (seeding.status_code, seeding.json()["detail"]) == (
        409,
        "the demo is being reset: wait until it is done",
    )
    assert crashed.status_code == 200, crashed.text
    says = "a crash during a posting is still under way: wait for it"
    assert [(r.status_code, r.json()["detail"]) for r in (during, again)] == [(409, says)] * 2


@pytest.mark.services
async def test_a_fresh_volume_on_an_old_database_starts_the_demo_over(
    tmp_path: Path, erp: Erp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def at_once(context: Context, documents: list[str]) -> list[object]:
        return []  # no worker runs here

    monkeypatch.setattr(seed, "settled", at_once)
    async with database_schema() as database:
        await crash.prepare(database.dsn)
        context = Context(
            database=database,
            documents=Documents(tmp_path / "documents"),
            temporal=await worker.connect(TEMPORAL, identity="bap-test"),
            task_queue=f"nobody-{time.monotonic_ns()}",
            erp_url=erp.url,
            calibration=FIXTURES / "calibration.json",
            page_cache=tmp_path / "pages",
            demo=True,
        )
        # A row of an earlier run, whose file is gone with that run's volume.
        async with await AsyncConnection.connect(database.dsn) as connection:
            await connection.execute(
                "INSERT INTO invoices (document, file_name, received_on)"
                " VALUES (%s, 'old.pdf', '2026-01-01')",
                ("0" * 64,),
            )
        try:
            sent = await seed.seed(context, FIXTURES)
            rows = await views.summaries(database.dsn, context.prefix, models.View.ALL, None, 100)
            again = await seed.seed(context, FIXTURES)
        finally:
            for invoice in files.manifest(FIXTURES).invoices:
                digest = context.documents.put(files.content(invoice, FIXTURES))
                with contextlib.suppress(RPCError):  # not started
                    handle = context.temporal.get_workflow_handle(context.workflow_id(digest))
                    await handle.terminate("test over")

    assert len(sent) == 24
    assert {row.document for row in rows} == set(sent)
    assert again == []


@pytest.mark.services
@pytest.mark.parametrize("demo", [False, True])
async def test_the_seed_ends_no_workflow_of_a_system_that_is_not_the_demo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, demo: bool
) -> None:
    """Without the demo's flag, and with the flag on the development database."""
    asked: list[str] = []

    async def held(*_: object) -> list[views.Row]:
        return [views.Row.model_construct(document="0" * 64)]

    async def running(_: Context, document: str) -> None:
        asked.append(document)

    monkeypatch.setattr(views, "summaries", held)
    monkeypatch.setattr(intake, "workflow_status", running)
    context = Context(
        database=Database(DSN),
        documents=Documents(tmp_path),
        temporal=await Client.connect("127.0.0.1:1", lazy=True),
        task_queue="",
        erp_url="",
        calibration=tmp_path,
        page_cache=tmp_path,
        demo=demo,
    )

    with pytest.raises(ValueError, match="refusing to empty"):
        await seed.seed(context, FIXTURES)

    assert asked == []


def test_the_seed_command_needs_the_demo_flag(tmp_path: Path) -> None:
    env = environment(
        tmp_path / "unused",
        BAP_DATABASE_URL="postgresql://nobody@127.0.0.1:1/nothing",
        BAP_TEMPORAL="127.0.0.1:1",
    )
    env.pop("BAP_DEMO", None)

    ran = subprocess.run(
        [sys.executable, "-m", "bap.demo.seed"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert ran.returncode == 1
    assert ran.stderr.strip() == "BAP_DEMO is not 1: the seed is for the demo only"


@pytest.mark.services
async def test_a_second_api_on_the_same_database_leaves_the_first_alone() -> None:
    name = f"bap_test_{uuid.uuid4().hex}"
    dsn = make_conninfo(DSN, dbname=name)

    async def start() -> None:
        await create_database(dsn)
        await migrate(dsn)
        await crash.prepare(dsn)

    try:
        await asyncio.gather(start(), start(), start())
        await crash.arm(dsn, "demo-d")
        await start()
        assert await crash.under_way(dsn)
    finally:
        async with await AsyncConnection.connect(DSN, autocommit=True) as admin:
            drop = sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)")
            await admin.execute(drop.format(sql.Identifier(name)))


def test_the_demo_certificate_is_for_this_software() -> None:
    found = worker.certification(FIXTURES / "calibration.json", worker.installed())

    assert not found.differences, f"{found.reason}: run `make demo-certificate` and commit it"
    assert any(c.threshold is not None for c in found.certificates)


def test_the_demo_names_its_own_certificate() -> None:
    """``reports/calibration.json`` is stale after each change of the code that decides."""
    compose = (ROOT / "docker-compose.yml").read_text()
    certificate = (files.FIXTURES / "calibration.json").as_posix()

    assert f"BAP_CALIBRATION: &demo-certificate {certificate}\n" in compose  # the API
    assert "BAP_CALIBRATION: *demo-certificate\n" in compose  # the worker


def test_no_demo_process_owns_the_network_of_the_others() -> None:
    """A restarted container gets a new network. Those that shared its old one would be cut off."""
    compose = (ROOT / "docker-compose.yml").read_text()

    assert compose.count("network_mode: service:net\n") == 5  # API, ERP, gateway, worker, interface
    assert compose.count("network_mode:") == 5


def test_the_demo_holds_what_it_promises() -> None:
    manifest = files.manifest(FIXTURES)
    groups = Counter(invoice.group for invoice in manifest.invoices)

    assert groups == {
        files.Group.ALONE: 14,
        files.Group.WAITS: 8,
        files.Group.REPEATED: 1,
        files.Group.HIDDEN: 1,
        files.Group.SPARE: 6,
    }
    waits = [i.shows for i in manifest.invoices if i.group is files.Group.WAITS]
    assert len(set(waits)) == len(waits)
    assert "Generated data" in manifest.note
    dev = range(data.DEV_FIRST_SEED, data.DEV_FIRST_SEED + data.SIZES["dev"])
    assert all(invoice.seed in dev for invoice in manifest.invoices)
    contents = [files.content(invoice, FIXTURES) for invoice in manifest.invoices]
    assert len(set(contents)) == len(contents)


def test_every_text_invoice_has_a_recorded_answer() -> None:
    """A scan is drawn differently on another platform, so scans are only checked in the image."""
    router = Router(anthropic.Anthropic(api_key="unused", base_url="http://127.0.0.1:1"))
    recordings = Recordings(FIXTURES / "recordings")
    missing: list[str] = []
    for invoice in files.manifest(FIXTURES).invoices:
        content = files.content(invoice, FIXTURES)
        opened = open_file(content)
        if opened.media_type != "application/pdf" or not opened.has_text_layer:
            continue
        request = router.arm_for(content).request(content)
        if recordings.load(JSON_OBJECT.validate_python(dict(request)), 0) is None:
            missing.append(invoice.file)

    assert not missing, "python -m bap.demo.record"


@pytest.fixture
def replay(tmp_path: Path) -> Iterator[str]:
    """A gateway that answers from the demo's recordings and holds no key."""
    port = free_port()
    env = environment(
        tmp_path / "unused",
        BAP_GATEWAY_MODE="replay",
        BAP_GATEWAY_PORT=str(port),
        BAP_RECORDINGS=str(FIXTURES / "recordings"),
        BAP_LEDGER=str(tmp_path / "spend.sqlite3"),
    )
    url = f"http://127.0.0.1:{port}"
    with (tmp_path / "gateway.log").open("wb") as out:
        process = subprocess.Popen(
            [sys.executable, "-m", "services.gateway"],
            cwd=ROOT,
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                httpx.get(f"{url}/healthz", trust_env=False).raise_for_status()
                break
            except httpx.TransportError:
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError((tmp_path / "gateway.log").read_text()) from None
                time.sleep(0.05)
        yield url
    finally:
        process.kill()
        process.wait(timeout=10)


@pytest.fixture
def erp(tmp_path: Path) -> Iterator[Erp]:
    server = Erp(tmp_path, BAP_ERP_COMMIT_DELAY="15")
    server.start()
    yield server
    server.kill()
    server.http.close()


@pytest.fixture
async def demo(tmp_path: Path, erp: Erp, replay: str) -> AsyncIterator[tuple[Context, Path]]:
    """The API with the demo routes, and the supervisor with its worker as a real process."""
    async with database_schema() as database:
        await crash.prepare(database.dsn)
        queue = f"test-{tmp_path.name}-{time.monotonic_ns()}"
        context = Context(
            database=database,
            documents=Documents(tmp_path / "documents"),
            temporal=await worker.connect(TEMPORAL, identity="bap-test"),
            task_queue=queue,
            erp_url=erp.url,
            calibration=FIXTURES / "calibration.json",
            page_cache=tmp_path / "pages",
            demo=True,
        )
        await seed._set_up(context, FIXTURES)  # pyright: ignore[reportPrivateUsage]
        env = environment(
            tmp_path / "unused",
            BAP_DEMO="1",
            BAP_DATABASE_URL=database.dsn,
            BAP_TEMPORAL=TEMPORAL,
            BAP_TASK_QUEUE=queue,
            BAP_ERP_URL=erp.url,
            BAP_GATEWAY_URL=replay,
            BAP_DOCUMENTS=str(tmp_path / "documents"),
            BAP_CALIBRATION=str(FIXTURES / "calibration.json"),
            BAP_ERP_COMMIT_DELAY="15",
        )
        log = tmp_path / "supervisor.log"
        with log.open("wb") as out:
            supervisor = subprocess.Popen(
                [sys.executable, "-m", "bap.demo.supervisor"],
                cwd=ROOT,
                env=env,
                stdout=out,
                stderr=subprocess.STDOUT,
            )
        try:
            yield context, log
        finally:
            for document in [context.documents.put(files.content(i, FIXTURES)) for i in
                             files.manifest(FIXTURES).invoices]:  # fmt: skip
                with contextlib.suppress(RPCError):  # not started, or finished
                    handle = context.temporal.get_workflow_handle(context.workflow_id(document))
                    await handle.terminate("test over")
            supervisor.terminate()  # it takes its worker with it
            supervisor.wait(timeout=30)


@pytest.mark.services
@pytest.mark.chaos
async def test_crash_during_posting_ends_with_one_entry(
    demo: tuple[Context, Path], erp: Erp
) -> None:
    context, log = demo
    transport = httpx.ASGITransport(create_app(context))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as api:
        response = await api.post("/api/demo/crash-during-posting", headers={"X-User": "Claire"})
        assert response.status_code == 200, response.text
        crashed = response.json()
        try:
            async with asyncio.timeout(150):
                while True:
                    body = (await api.get(f"/api/invoices/{crashed['id']}")).json()
                    if body["summary"]["phase"] == "posted":
                        break
                    await asyncio.sleep(0.5)
        finally:
            print(log.read_text())

    actions = [event["action"] for event in body["events"]]
    story = [
        "ready -> dispatched",
        "worker lost",
        "worker back",
        "searching the ERP",
        "found once in the ERP",
        "dispatched -> confirmed",
    ]
    assert [a for a in actions if a in story] == story
    assert "SIGKILL" in log.read_text()
    assert len(erp.ledger(crashed["reference"])) == 1
    assert erp.requests("POST", "/api/ecritures") == 1
