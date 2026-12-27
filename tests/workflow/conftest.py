from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from workflow_harness import System, running_system


@pytest.fixture
async def system(tmp_path: Path) -> AsyncIterator[System]:
    async with running_system(tmp_path) as running:
        yield running
