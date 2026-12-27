"""The demo's own database on the shared server."""

from psycopg import AsyncConnection, sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo


async def create_database(dsn: str) -> None:
    """Create the database that ``dsn`` names, if the server does not have it."""
    name = conninfo_to_dict(dsn)["dbname"]
    assert isinstance(name, str)
    server = make_conninfo(dsn, dbname="postgres")
    async with await AsyncConnection.connect(server, autocommit=True) as connection:
        cursor = await connection.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,))
        if await cursor.fetchone() is None:
            await connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))


async def empty_schema(dsn: str) -> None:
    """Drop everything in the schema that ``dsn`` writes to. Never in the development books."""
    async with await AsyncConnection.connect(dsn, autocommit=True) as connection:
        cursor = await connection.execute("SELECT current_database(), current_schema()")
        row = await cursor.fetchone()
        assert row is not None
        database, schema = row
        if (database, schema) == ("bap", "public"):
            raise ValueError("refusing to empty the development database")
        name = sql.Identifier(str(schema))
        await connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(name))
        await connection.execute(sql.SQL("CREATE SCHEMA {}").format(name))
