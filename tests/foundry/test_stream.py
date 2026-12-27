from collections import Counter

from bap.contracts import History
from bap.foundry import oracle, stream


def _planned(history: History) -> bool:
    return any(tag.startswith("problem:") for tag in history.tags)


def test_stream_shares_suppliers_and_is_ordered() -> None:
    year = stream(7)
    assert 1080 <= len(year) <= 1320
    assert [h.received_on for h in year] == sorted(h.received_on for h in year)
    assert {h.received_on.month for h in year} == set(range(1, 13))
    assert len({h.history_id for h in year}) == len(year)

    suppliers = Counter(h.records.suppliers[0].supplier_id for h in year)
    assert 30 <= len(suppliers) <= 40
    for history in year:
        assert oracle(history).should_approve != _planned(history), history.history_id

    # What was approved earlier is on the books of the same supplier's later invoices.
    posted: dict[str, set[str]] = {}
    for history in year:
        supplier = history.records.suppliers[0].supplier_id
        on_books = {i.number for i in history.records.invoices}
        assert posted.get(supplier, set()) <= on_books
        doc = history.xml or history.page
        assert doc is not None
        if not _planned(history):
            posted.setdefault(supplier, set()).add(doc.number.value or "")

    # Errors cluster: some suppliers cause far more than others.
    problems = Counter(h.records.suppliers[0].supplier_id for h in year if _planned(h))
    shares = sorted(problems[s] / n for s, n in suppliers.items())
    assert shares[0] < 0.15 < 0.4 < shares[-1]
    assert 0.12 <= sum(problems.values()) / len(year) <= 0.30


def test_stream_is_deterministic_and_respects_months() -> None:
    assert [h.model_dump_json() for h in stream(3, months=1)] == [
        h.model_dump_json() for h in stream(3, months=1)
    ]
    assert {h.received_on.month for h in stream(3, months=2)} == {1, 2}
