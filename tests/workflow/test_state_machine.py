"""Any order of calls on the posting table, checked against a model of the protocol.

Three postings, one per workflow, want the two units of one article on one order. A client of the
store reserves as ``prepare`` does: it reads the revision, then the other rows, and asks only if a
unit is free. However late that ``reserve`` comes, the rows never hold more than two units.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import pytest
from erp_harness import posting as example_request
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from psycopg import AsyncConnection
from workflow_harness import database_schema

from bap.contracts import POSTING_TRANSITIONS, Mode, PostingRequest, PostingState
from bap.db.store import Database, IllegalTransition

pytestmark = pytest.mark.services

S = PostingState
ACCEPTED = 2
HOLDS = {S.READY, S.DISPATCHED, S.UNRESOLVED, S.CONFIRMED, S.DISCREPANT}
NAMES = st.sampled_from(["A", "B", "C"])
# An offset of -1 is a late call that still names the previous attempt.
OFFSET = st.sampled_from([0, 0, 0, -1])
OPERATIONS = st.one_of(
    st.tuples(st.just("read"), NAMES),
    st.tuples(st.just("reserve"), NAMES, OFFSET, st.booleans()),
    st.tuples(st.just("dispatch"), NAMES, OFFSET, st.booleans()),
    st.tuples(
        st.just("move"),
        NAMES,
        st.sampled_from(
            [
                (source, target)
                for source, to in POSTING_TRANSITIONS.items()
                for target in sorted(to)
                if target is not S.DISPATCHED and (target is not S.READY or source is S.UNRESOLVED)
            ]
        ),
        OFFSET,
    ),
    st.tuples(st.just("release"), NAMES),
    st.tuples(st.just("kill"), st.booleans()),
    st.tuples(st.just("mode"), st.sampled_from(list(Mode))),
)


@dataclass
class Row:
    state: PostingState
    attempt: int
    sends: int = 0
    releases: int = 0
    """Times the ledger said it never arrived."""


@dataclass
class Model:
    rows: dict[str, Row] = field(default_factory=dict[str, Row])
    seen: dict[str, tuple[int, bool]] = field(default_factory=dict[str, tuple[int, bool]])
    """What each client read: the revision, and whether a unit was free."""
    revision: int = 0
    kill: bool = False
    mode: Mode = Mode.AUTOMATIC

    def may_send(self, person: bool) -> bool:
        allowed = self.mode is Mode.AUTOMATIC or (self.mode is Mode.ASSISTED and person)
        return not self.kill and allowed

    def holding(self, but: str = "") -> int:
        return sum(row.state in HOLDS for name, row in self.rows.items() if name != but)


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    async with database_schema() as shared:
        yield shared


async def fresh(database: Database) -> None:
    """One schema serves all examples: migrating one for each is most of the test's time."""
    async with await AsyncConnection.connect(database.dsn, autocommit=True) as connection:
        await connection.execute("DELETE FROM postings")
        await connection.execute("DELETE FROM supplier_revisions")
    await database.set_mode(Mode.AUTOMATIC, "test")
    await database.set_kill_switch(False, "test")


@settings(
    max_examples=60,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
@given(st.lists(OPERATIONS, max_size=30))
async def test_no_sequence_of_calls_sends_twice_or_holds_too_much(
    database: Database,
    operations: list[tuple[object, ...]],
) -> None:
    requests: dict[str, PostingRequest] = {n: example_request(f"BAP-{n}") for n in "ABC"}
    model = Model()
    await fresh(database)
    for operation in operations:
        match operation:
            case ("read", str(name)):
                revision = await database.revision("F001")
                assert revision == model.revision
                model.seen[name] = revision, model.holding(but=name) < ACCEPTED
            case ("reserve", str(name), int(offset), bool(person)):
                revision, free = model.seen.get(name, (-1, False))
                if not free:
                    continue  # it was shown full books, and a person is asked
                row = model.rows.get(name)
                got = await database.reserve(
                    requests[name],
                    "hash",
                    name,
                    "run",
                    revision=revision,
                    attempt=None if row is None else row.attempt + offset,
                    person="Claire" if person else None,
                )
                assert (got is None) == (revision != model.revision)
                if got is None:
                    continue
                if row is None:
                    model.rows[name] = Row(S.READY, 1)
                    model.revision += 1
                elif offset == 0 and (
                    row.state in (S.READY, S.VOID) or (row.state is S.REJECTED and person)
                ):
                    row.attempt += row.state is not S.READY
                    row.state = S.READY
                    model.revision += 1
            case ("dispatch", str(name), int(offset), bool(person)) if name in model.rows:
                row = model.rows[name]
                expected = row.state is S.READY and offset == 0 and model.may_send(person)
                got = await database.transition(
                    requests[name].business_key,
                    S.READY,
                    S.DISPATCHED,
                    attempt=row.attempt + offset,
                    person_approved=person,
                    payload_hash="hash",
                )
                assert (got is not None) == expected
                if expected:
                    row.state = S.DISPATCHED
                    row.sends += 1
            case ("move", str(name), (PostingState() as source, PostingState() as target), int(o)):
                if name not in model.rows:
                    continue
                row = model.rows[name]
                expected = row.state is source and o == 0
                got = await database.transition(
                    requests[name].business_key, source, target, attempt=row.attempt + o
                )
                assert (got is not None) == expected
                if expected:
                    row.state = target
                    row.attempt += target in (S.READY, S.VOID)
                    row.releases += target is S.READY
            case ("release", str(name)):
                await database.release(name, "given up")
                row = model.rows.get(name)
                if row is not None and row.state is S.READY:
                    row.state = S.VOID
                    row.attempt += 1
            case ("kill", bool(on)):
                await database.set_kill_switch(on, "test")
                model.kill = on
            case ("mode", Mode() as mode):
                await database.set_mode(mode, "test")
                model.mode = mode
            case ("dispatch", *_):
                continue
            case _:
                raise AssertionError(operation)
        for name, row in model.rows.items():
            stored = await database.posting(requests[name].business_key)
            assert stored is not None
            assert (stored.state, stored.attempt) == (row.state, row.attempt)
            assert stored.workflow_id == name
            # One send per reservation that the ERP did not refuse, or the ledger released.
            assert row.sends <= row.attempt
        assert model.holding() <= ACCEPTED


async def test_a_transition_outside_the_table_is_refused() -> None:
    async with database_schema() as database:
        with pytest.raises(IllegalTransition):
            await database.transition("any", S.CONFIRMED, S.READY, attempt=1)
        with pytest.raises(IllegalTransition):  # only ``reserve`` reopens
            await database.transition("any", S.VOID, S.READY, attempt=1)
