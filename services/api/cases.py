"""A person takes a case, or gives it back."""

from psycopg import AsyncConnection
from psycopg.rows import TupleRow

# One statement, so that of two who take a case at the same moment one finds it taken: the second
# waits for the row and then looks at it again. The audit trail is written with the change.
CHANGE = """
WITH changed AS (
    UPDATE invoices SET holder = %(after)s
    WHERE document = %(document)s AND holder IS NOT DISTINCT FROM %(before)s
    RETURNING document)
INSERT INTO events (workflow_id, step, actor, action, data)
SELECT %(workflow_id)s, NULL, %(user)s, %(action)s, '{}' FROM changed
"""


async def change(
    connection: AsyncConnection[TupleRow], document: str, workflow_id: str, user: str, held: bool
) -> str | None:
    """Take (``held``) or give back. The name of another who has the case, if that is why
    nothing changed; None when the case is now as asked.
    """
    cursor = await connection.execute(
        CHANGE,
        {
            "document": document,
            "workflow_id": workflow_id,
            "user": user,
            "before": None if held else user,
            "after": user if held else None,
            "action": "taken" if held else "given back",
        },
    )
    if cursor.rowcount == 1:
        return None
    cursor = await connection.execute(
        "SELECT holder FROM invoices WHERE document = %s", (document,)
    )
    row = await cursor.fetchone()
    holder = None if row is None else row[0]
    return None if holder == user else holder
