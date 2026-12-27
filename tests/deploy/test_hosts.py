"""The Host names that the ERP and the gateway answer to: their own machine, and what
``BAP_ALLOWED_HOSTS`` adds, such as the name of a Service.
"""

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import uvicorn
from starlette.types import ASGIApp

from services.erp import __main__ as erp
from services.gateway import __main__ as gateway

SERVICES = [pytest.param(erp.main, "erp", id="erp"), pytest.param(gateway.main, "gateway")]


@pytest.fixture
def start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Callable[[Callable[[], None], str | None], ASGIApp]:
    """The application that ``main`` would serve with this value of the variable."""

    def started(main: Callable[[], None], allowed: str | None) -> ASGIApp:
        served: list[ASGIApp] = []

        def serve(app: ASGIApp, **options: object) -> None:
            served.append(app)

        monkeypatch.setattr(uvicorn, "run", serve)
        monkeypatch.setenv("BAP_ERP_DB", str(tmp_path / "erp.sqlite3"))
        monkeypatch.setenv("BAP_LEDGER", str(tmp_path / "spend.sqlite3"))
        monkeypatch.delenv("BAP_GATEWAY_MODE", raising=False)
        monkeypatch.delenv("BAP_ALLOWED_HOSTS", raising=False)
        if allowed is not None:
            monkeypatch.setenv("BAP_ALLOWED_HOSTS", allowed)
        main()
        return served[0]

    return started


async def status(app: ASGIApp, host: str) -> int:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://127.0.0.1"
    ) as client:
        return (await client.get("/healthz", headers={"host": host})).status_code


@pytest.mark.parametrize(("main", "name"), SERVICES)
async def test_a_service_name_is_refused_unless_it_is_set(
    start: Callable[[Callable[[], None], str | None], ASGIApp],
    main: Callable[[], None],
    name: str,
) -> None:
    app = start(main, None)
    assert await status(app, f"{name}:8200") == 400
    assert await status(app, "localhost:8200") == 200


@pytest.mark.parametrize(("main", "name"), SERVICES)
async def test_a_set_name_is_added_to_the_two_that_stay(
    start: Callable[[Callable[[], None], str | None], ASGIApp],
    main: Callable[[], None],
    name: str,
) -> None:
    app = start(main, f"other, {name}")
    for host in (name, "other", "127.0.0.1", "localhost"):
        assert await status(app, f"{host}:8200") == 200
    assert await status(app, "evil.example") == 400


@pytest.mark.parametrize(("main", "name"), SERVICES)
@pytest.mark.parametrize("value", ["*", "erp,*", "*.example"])
def test_a_pattern_is_refused(
    start: Callable[[Callable[[], None], str | None], ASGIApp],
    main: Callable[[], None],
    name: str,
    value: str,
) -> None:
    with pytest.raises(SystemExit, match="BAP_ALLOWED_HOSTS"):
        start(main, value)
