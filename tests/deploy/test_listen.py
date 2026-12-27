"""The ERP and the gateway listen on 127.0.0.1 unless the cluster says otherwise."""

from pathlib import Path

import pytest
import uvicorn

from services.erp import __main__ as erp
from services.gateway import __main__ as gateway


@pytest.mark.parametrize(
    ("main", "variable"),
    [(erp.main, "BAP_ERP_LISTEN"), (gateway.main, "BAP_GATEWAY_LISTEN")],
)
@pytest.mark.parametrize(("given", "host"), [(None, "127.0.0.1"), ("0.0.0.0", "0.0.0.0")])  # noqa: S104
def test_listen_address(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    main: object,
    variable: str,
    given: str | None,
    host: str,
) -> None:
    served: list[str] = []

    def serve(app: object, *, host: str, **options: object) -> None:
        served.append(host)

    monkeypatch.setattr(uvicorn, "run", serve)
    monkeypatch.setenv("BAP_ERP_DB", str(tmp_path / "erp.sqlite3"))
    monkeypatch.setenv("BAP_LEDGER", str(tmp_path / "spend.sqlite3"))
    monkeypatch.delenv("BAP_GATEWAY_MODE", raising=False)
    monkeypatch.delenv(variable, raising=False)
    if given:
        monkeypatch.setenv(variable, given)
    assert callable(main)
    main()
    assert served == [host]
