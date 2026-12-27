"""Any order of calls on the posting table, checked against a model of the protocol."""

from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from erp_harness import posting as example_request
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from psycopg import AsyncConnection
from workflow_harness import database_schema

from bap.contracts import POSTING_TRANSITIONS, Mode, PostingState
from bap.db.store import Database, IllegalTransition

pytestmark = pytest.mark.services

S = PostingState
# An offset of -1 is a late call that still names the previous attempt.
OFFSET = st.sampled_from([0, 0, 0, -1])
OPERATIONS = st.one_of(
    st.tuples(st.just("dispatch"), OFFSET, st.booleans()),
    st.tuples(st.just("withdraw"), OFFSET),
    st.tuples(
        st.just("move"),
        st.sampled_from(
            [(source, target) for source, to in POSTING_TRANSITIONS.items() for target in to]
        ),
        OFFSET,
    ),
    # REJECTED -> READY also needs a person and the workflow that owns the row.
    st.tuples(st.just("reopen"), OFFSET, st.booleans()),
    st.tuples(st.just("kill"), st.booleans()),
    st.tuples(st.just("mode"), st.sampled_from(list(Mode))),
    st.tuples(st.just("prepare")),
)


@dataclass
class Model:
    state: PostingState = S.READY
    attempt: int = 1
    kill: bool = False
    mode: Mode = Mode.AUTOMATIC
    sends: int = 0
    resubmissions: int = 0

    def may_send(self, person: bool) -> bool:
        allowed = self.mode is Mode.AUTOMATIC or (self.mode is Mode.ASSISTED and person)
        return not self.kill and allowed


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    async with database_schema() as shared:
        yield shared


async def fresh(database: Database) -> None:
    """One schema serves all examples: migrating one for each is most of the test's time."""
    async with await AsyncConnection.connect(database.dsn, autocommit=True) as connection:
        await connection.execute("DELETE FROM postings")
    await database.set_mode(Mode.AUTOMATIC, "test")
    await database.set_kill_switch(False, "test")


@settings(
    max_examples=60,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
@given(st.lists(OPERATIONS, max_size=25))
async def test_no_sequence_of_calls_sends_twice_from_one_ready(
    database: Database,
    operations: list[tuple[object, ...]],
) -> None:
    request = example_request("BAP-PROPERTY")
    key = request.business_key
    model = Model()
    await fresh(database)
    await database.prepare(request, "hash", "workflow", "run", None)
    for operation in operations:
        match operation:
            case ("dispatch", int(offset), bool(person)):
                expected = model.state is S.READY and offset == 0 and model.may_send(person)
                got = await database.transition(
                    key,
                    S.READY,
                    S.DISPATCHED,
                    attempt=model.attempt + offset,
                    person_approved=person,
                    payload_hash="hash",
                )
                assert (got is not None) == expected
                if expected:
                    model.state = S.DISPATCHED
                    model.sends += 1
            case ("withdraw", int(offset)):
                await database.withdraw(key, model.attempt + offset)
                if model.state is S.READY and offset == 0:
                    model.attempt += 1
            case ("move", (PostingState() as source, PostingState() as target), int(offset)):
                if target is S.DISPATCHED or source is S.REJECTED:
                    continue  # covered by "dispatch" and "reopen"
                expected = model.state is source and offset == 0
                got = await database.transition(key, source, target, attempt=model.attempt + offset)
                assert (got is not None) == expected
                if expected:
                    model.state = target
                    if target is S.READY:
                        model.attempt += 1
                        model.resubmissions += 1
            case ("reopen", int(offset), bool(own)):
                expected = model.state is S.REJECTED and offset == 0 and own
                got = await database.transition(
                    key,
                    S.REJECTED,
                    S.READY,
                    attempt=model.attempt + offset,
                    actor="Claire",
                    owner=("workflow" if own else "another workflow", "run"),
                )
                assert (got is not None) == expected
                if expected:
                    model.state = S.READY
                    model.attempt += 1
                    model.resubmissions += 1
            case ("kill", bool(on)):
                await database.set_kill_switch(on, "test")
                model.kill = on
            case ("mode", Mode() as mode):
                await database.set_mode(mode, "test")
                model.mode = mode
            case ("prepare",):
                attempt = model.attempt
                await database.prepare(request, "other", "another workflow", "run", None)
                await database.prepare(request, "other", "workflow", "run", attempt - 1)
                await database.prepare(request, "hash", "workflow", "run", attempt)
            case _:
                raise AssertionError(operation)
        stored = await database.posting(key)
        assert stored is not None
        assert (stored.state, stored.attempt) == (model.state, model.attempt)
        assert stored.workflow_id == "workflow"
        assert stored.payload_hash == "hash"  # no late or foreign write got in
        # One send for the first READY, and one for each return to it on the ledger.
        assert model.sends <= 1 + model.resubmissions


async def test_a_transition_outside_the_table_is_refused() -> None:
    async with database_schema() as database:
        with pytest.raises(IllegalTransition):
            await database.transition("any", S.CONFIRMED, S.READY, attempt=1)
