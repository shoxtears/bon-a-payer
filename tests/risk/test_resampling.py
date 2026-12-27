from bap.risk.bootstrap import paired_resampling


def test_a_rule_that_orders_like_ours_differs_by_nothing() -> None:
    approved = [True] * 50 + [False] * 50
    loss = [False] * 50 + [True] * 50
    same = [float(a) for a in approved]

    found = paired_resampling({"same": same}, approved, loss, seed=1, resamples=200)

    assert found is not None
    # a resample with more copies of the unapproved half than n still takes only the approved
    assert found["same"] == (0.0, 0.0)


def test_a_rule_without_an_order_is_wrong_as_often_as_the_invoices() -> None:
    approved = [True] * 500 + [False] * 500
    loss = [False] * 500 + [True] * 500

    found = paired_resampling({"flat": [0.0] * 1000}, approved, loss, seed=1)

    assert found is not None
    low, high = found["flat"]
    assert 0.44 < low < 0.5 < high < 0.56


def test_no_approval_gives_no_interval() -> None:
    assert paired_resampling({"a": [1.0, 0.0]}, [False, False], [True, True], seed=1) is None
