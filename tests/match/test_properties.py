from collections.abc import Iterator
from decimal import Decimal
from typing import cast

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from strategies import World, worlds
from worlds import RECEIVED

from bap.contracts import CheckName, CheckStatus, Field, InvoiceReading, Model
from bap.match import run_checks

SLOW = settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])


def changed_values(node: object, new: object) -> Iterator[object]:
    """Every copy of ``node`` with exactly one read value replaced by ``new``, None or same type."""
    if isinstance(node, Field):
        field = cast("Field[object]", node)
        if field.value is not None and (new is None or type(field.value) is type(new)):
            yield field.model_copy(update={"value": new})
    elif isinstance(node, tuple):
        items = cast("tuple[object, ...]", node)
        for index, item in enumerate(items):
            for changed in changed_values(item, new):
                yield (*items[:index], changed, *items[index + 1 :])
    elif isinstance(node, Model):
        for name, value in node:
            for changed in changed_values(value, new):
                yield node.model_copy(update={name: changed})


def variants(reading: InvoiceReading, new: object) -> Iterator[InvoiceReading]:
    for half, doc in (("page", reading.page), ("xml", reading.xml)):
        for changed in changed_values(doc, new):
            yield reading.model_copy(update={half: changed})


@SLOW
@given(worlds())
def test_a_valid_invoice_is_neither_failed_nor_missing(world: World) -> None:
    for result in run_checks(world.reading, world.records, RECEIVED):
        allowed = {CheckStatus.CONFIRMED}
        if result.name is CheckName.XML_MATCHES_PAGE and None in (
            world.reading.page,
            world.reading.xml,
        ):
            allowed = {CheckStatus.NOT_APPLICABLE}
        if result.name is CheckName.BINDING and world.reading.page is None:
            allowed = {CheckStatus.NOT_APPLICABLE}
        assert result.status in allowed, f"{result.name}: {result.reason}"


@settings(SLOW, max_examples=60)
@given(worlds())
def test_dropping_a_value_never_turns_confirmed_into_failed(world: World) -> None:
    before = run_checks(world.reading, world.records, RECEIVED)
    for reading in variants(world.reading, None):
        after = run_checks(reading, world.records, RECEIVED)
        for old, new in zip(before, after, strict=True):
            if old.status is CheckStatus.CONFIRMED:
                assert new.status is not CheckStatus.FAILED, f"{new.name}: {new.reason}"


@settings(SLOW, max_examples=30)
@given(
    worlds(),
    st.sampled_from(["", "   ", "-/.", "\x00", "S.A.S.", "ß ﬁ ²"])
    | st.sampled_from([Decimal(0), Decimal(-1), Decimal("1E+999999"), Decimal("1E-999999")]),
)
def test_strange_values_never_raise(world: World, strange: object) -> None:
    for reading in variants(world.reading, strange):
        assert len(run_checks(reading, world.records, RECEIVED)) == len(CheckName)
