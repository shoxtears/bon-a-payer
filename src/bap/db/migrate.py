"""``python -m bap.db.migrate``: apply the numbered SQL files that are not applied yet."""

import asyncio
import os
from pathlib import Path

from psycopg import AsyncConnection

from bap.db import DEFAULT_DSN

MIGRATIONS = Path(__file__).parent / "migrations"


async def migrate(dsn: str) -> list[str]:
    """Apply in one transaction and return the names of the files applied."""
    applied: list[str] = []
    async with await AsyncConnection.connect(dsn) as connection:
        # Two starting workers must not apply the same file.
        await connection.execute("SELECT pg_advisory_xact_lock(hashtext('bap.migrate'))")
        await connection.execute("CREATE TABLE IF NOT EXISTS migrations (name text PRIMARY KEY)")
        cursor = await connection.execute("SELECT name FROM migrations")
        done = {name for (name,) in await cursor.fetchall()}
        for file in sorted(MIGRATIONS.glob("*.sql")):
            if file.name not in done:
                await connection.execute(file.read_bytes())
                await connection.execute("INSERT INTO migrations VALUES (%s)", (file.name,))
                applied.append(file.name)
    return applied


if __name__ == "__main__":
    print(asyncio.run(migrate(os.environ.get("BAP_DATABASE_URL", DEFAULT_DSN))))
