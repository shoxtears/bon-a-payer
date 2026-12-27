from collections.abc import Iterator
from pathlib import Path

import pytest
from erp_harness import Erp


@pytest.fixture
def erp(tmp_path: Path) -> Iterator[Erp]:
    server = Erp(tmp_path)
    server.start()
    yield server
    server.kill()
    server.http.close()
