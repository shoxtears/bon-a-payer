"""A person takes a case, or gives it back."""

from psycopg import AsyncConnection
from psycopg.rows import TupleRow

# Who has a case is what the audit trail says since the invoice was last received. One statement
# adds to it, and its step names the entry it follows: of two who take a case at the same moment
# both follow the same one, and the second finds the step taken.
CHANGE = """
WITH s AS (
    SELECT coalesce(max(id), 0) AS since FROM events
    WHERE workflow_id = %(workflow_id)s AND action = 'received'),
h AS (
    SELECT e.id, e.action, e.actor FROM events e, s
    WHERE e.workflow_id = %(workflow_id)s AND e.id > s.since
    AND e.action IN ('taken', 'given back') ORDER BY e.id DESC LIMIT 1)
INSERT INTO events (workflow_id, step, actor, action, data)
SELECT %(workflow_id)s, 'case:' || s.since || ':' || coalesce(h.id, 0), %(user)s, %(action)s, '{}'
FROM s LEFT JOIN h ON true
WHERE CASE WHEN %(held)s THEN h.action IS DISTINCT FROM 'taken'
    ELSE h.action = 'taken' AND h.actor = %(user)s END
ON CONFLICT (workflow_id, step) DO NOTHING
"""
HOLDER = """
SELECT CASE action WHEN 'taken' THEN actor END FROM events
WHERE workflow_id = %(workflow_id)s AND action IN ('taken', 'given back') AND id > (
    SELECT coalesce(max(id), 0) FROM events
    WHERE workflow_id = %(workflow_id)s AND action = 'received')
ORDER BY id DESC LIMIT 1
"""


async def change(
    connection: AsyncConnection[TupleRow], workflow_id: str, user: str, held: bool
) -> str | None:
    """Take (``held``) or give back. The name of another who has the case, if that is why
    nothing changed; None when the case is now as asked.
    """
    values = {
        "workflow_id": workflow_id,
        "user": user,
        "held": held,
        "action": "taken" if held else "given back",
    }
    cursor = await connection.execute(CHANGE, values)
    if cursor.rowcount == 1:
        return None
    cursor = await connection.execute(HOLDER, values)
    row = await cursor.fetchone()
    holder = None if row is None else row[0]
    return None if holder == user else holder
