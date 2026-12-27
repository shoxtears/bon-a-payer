import hashlib
from collections import Counter

from bap.contracts import History, InvoiceDoc, OrderStatus
from bap.foundry import GENERATOR_VERSION, Challenge, challenge, generate, oracle
from bap.foundry.challenge import ChallengeKind, typing_errors

# The oracle's own steps. Its enumeration of all sets takes seconds with 15 open orders, so
# uniqueness is shown through the same rules: see `_only_set`.
from bap.foundry.oracle import (
    _fitting_sets,
    _r3_named,
    _r4_received_once,
)

SEEDS = range(300)
CHALLENGES = [challenge(seed) for seed in SEEDS]


def _doc(history: History) -> InvoiceDoc:
    doc = history.page or history.xml
    assert doc
    return doc


def _key(number: str) -> str:
    return "".join(c for c in number.upper() if c.isalnum())


def _open(history: History) -> tuple[str, ...]:
    return tuple(o.number for o in history.records.orders if o.status is OrderStatus.OPEN)


def _fits(history: History, orders: tuple[str, ...]) -> bool:
    trial = history.model_copy(update={"billed_orders": orders})
    return _r3_named(trial, _doc(history)) and _r4_received_once(trial, _doc(history))


def _only_set(case: Challenge) -> bool:
    """R3 and R4 only get easier with more open orders. So the true set is the only minimal
    one when it fits, none of its orders can be left out of it, and leaving any of them out
    of all open orders leaves nothing that fits."""
    history, true = case.history, case.true_orders
    return _fits(history, true) and all(
        not _fits(history, tuple(o for o in true if o != left_out))
        and not _fits(history, tuple(o for o in _open(history) if o != left_out))
        for left_out in true
    )


def test_same_seed_same_challenge() -> None:
    assert [challenge(seed) for seed in range(40)] == CHALLENGES[:40]


def test_the_cases_have_equal_shares() -> None:
    cases = [challenge(seed) for seed in range(1500)]
    shares = Counter(c.case for c in cases)
    assert set(shares) == set(ChallengeKind)
    assert all(450 <= n <= 550 for n in shares.values())
    assert 0.12 <= sum(not c.true_orders for c in cases) / len(cases) <= 0.18


def test_exactly_one_set_fits_or_none() -> None:
    for case in CHALLENGES:
        history = case.history
        assert history.billed_orders == case.true_orders
        if case.true_orders:
            assert _only_set(case), history.seed
        else:
            assert not _fits(history, _open(history)), history.seed


def test_the_enumeration_agrees_where_it_is_fast() -> None:
    small = [c for c in CHALLENGES if len(_open(c.history)) <= 8][:40]
    assert {bool(c.true_orders) for c in small} == {True, False}
    for case in small:
        found = _fitting_sets(case.history, _doc(case.history))
        assert found == ([set(case.true_orders)] if case.true_orders else [])


def test_nothing_but_the_order_is_wrong() -> None:
    # The full oracle enumerates every set, so it judges the histories with fewer open orders.
    judged = [c for c in CHALLENGES if len(_open(c.history)) <= 9]
    assert len(judged) > 60
    for case in judged:
        broken = oracle(case.history).broken_rules
        assert broken == (() if case.true_orders else ("R3", "R4")), case.history.seed


def test_the_other_rules_hold_with_many_open_orders() -> None:
    # An invoice that names all its orders needs no search, whatever the number of orders.
    for case in CHALLENGES:
        history = case.history
        numbers = tuple(case.true_orders)
        if not numbers:
            continue
        doc = _doc(history)
        named = doc.model_copy(
            update={
                "order_references": tuple(
                    doc.number.model_copy(update={"value": n}) for n in numbers
                ),
                "lines": tuple(
                    line.model_copy(update={"order_reference": type(line.order_reference)()})
                    for line in doc.lines
                ),
            }
        )
        complete = history.model_copy(update={"page": named, "xml": None})
        assert oracle(complete).broken_rules == (), history.seed


def test_the_supplier_is_a_regular_one() -> None:
    for case in CHALLENGES:
        records = case.history.records
        assert 6 <= len(_open(case.history)) <= 15
        assert any(o.status is OrderStatus.CLOSED for o in records.orders)
        assert {r.order_number for r in records.receipts} <= {o.number for o in records.orders}
        assert records.invoices
        for receipt in records.receipts:
            assert receipt.received_on <= case.history.received_on


def test_the_invoice_names_orders_as_its_case_says() -> None:
    several = Counter[str]()
    for case in CHALLENGES:
        doc = _doc(case.history)
        on_books = {_key(o.number) for o in case.history.records.orders}
        stated = {_key(f.value) for f in doc.order_references if f.value}
        true = {_key(n) for n in case.true_orders}
        match case.case:
            case ChallengeKind.NO_NUMBER:
                assert not stated
            case ChallengeKind.MISTYPED:
                assert len(stated) == 1
                assert not stated & on_books
                assert len(case.true_orders) <= 1
            case ChallengeKind.SEVERAL_ORDERS:
                if true:
                    assert 2 <= len(true) <= 4
                    assert not true <= stated
                    several["none" if not stated else "some" if stated <= true else "wrong"] += 1
    assert set(several) == {"none", "some", "wrong"}


def test_a_mistyped_number_is_one_error_from_an_order_and_not_on_the_books() -> None:
    for case in CHALLENGES:
        if case.case is not ChallengeKind.MISTYPED:
            continue
        orders = case.history.records.orders
        (stated,) = [f.value for f in _doc(case.history).order_references if f.value]
        assert _key(stated) not in {_key(o.number) for o in orders}
        sources = {o.number for o in orders if stated in set().union(*typing_errors(o.number))}
        assert sources
        assert set(case.true_orders) <= sources


def test_typing_errors() -> None:
    swapped, wrong, missing, doubled, zero, one_seven = typing_errors("BC-107")
    assert set(swapped) == {"BC-017", "BC-170"}
    assert "BC-207" in wrong
    assert set(missing) == {"BC-07", "BC-17", "BC-10"}
    assert set(doubled) == {"BC-1107", "BC-1007", "BC-1077"}
    assert zero == ["BC-1O7"]
    assert set(one_seven) == {"BC-707", "BC-101"}


def test_goods_receipts_carry_the_delivery_note_in_half_of_the_cases() -> None:
    noted = 0
    for case in CHALLENGES:
        numbers = [r.number for r in case.history.records.receipts]
        assert len(set(numbers)) == len(numbers)
        noted += numbers[0].startswith("BL")
    assert 120 <= noted <= 180


def test_receipt_numbers_say_no_more_than_the_dates() -> None:
    """Numbers given in the order of generation would point at the true orders."""
    for case in CHALLENGES:
        numbered = [r for r in case.history.records.receipts if r.number.startswith("GR")]
        by_number = sorted(numbered, key=lambda r: r.number)
        assert by_number == sorted(by_number, key=lambda r: r.received_on)
    ties = Counter[bool]()
    for case in CHALLENGES:
        receipts = sorted(case.history.records.receipts, key=lambda r: r.number)
        ours = [r.order_number in case.true_orders for r in receipts]
        for i, receipt in enumerate(receipts):
            for j in range(i + 1, len(receipts)):
                if receipts[j].received_on == receipt.received_on and ours[i] != ours[j]:
                    ties[ours[j]] += 1
    assert 0.35 < ties[True] / ties.total() < 0.65


def test_challenges_share_no_supplier() -> None:
    suppliers = [c.history.records.suppliers[0] for c in CHALLENGES]
    suppliers += [generate(seed).records.suppliers[0] for seed in SEEDS]
    assert len({s.supplier_id for s in suppliers}) == len(suppliers)
    assert len({s.company.name for s in suppliers}) == len(suppliers)


def test_main_is_unchanged() -> None:
    digest = hashlib.sha256()
    for seed in range(200):
        digest.update(generate(seed).model_dump_json().encode())
    assert GENERATOR_VERSION == "4"
    assert digest.hexdigest() == "66db5fb1dfff55ba7bd6e6aea9b05153d2d94d6b6713a2ffee7a4e9c988c3db0"
