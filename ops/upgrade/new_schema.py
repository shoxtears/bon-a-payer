"""A pytest plugin: run this checkout's tests on the schema of a newer version.

``BAP_MIGRATIONS=<newer>/bap/db/migrations python -m pytest -p ops.upgrade.new_schema ...``
"""

import os
from pathlib import Path

import bap.db.migrate


def pytest_configure() -> None:
    bap.db.migrate.MIGRATIONS = Path(os.environ["BAP_MIGRATIONS"])
