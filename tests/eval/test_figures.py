"""The two figures of the opening on hand made numbers."""

from decimal import Decimal

from bap.eval import confirm, figures, results


def first_version(*, wrong: int) -> confirm.H1:
    stop = confirm.StopResult(
        alpha=Decimal("0.01"),
        threshold=1,
        invoices=1000,
        approvals=700,
        straight_through=0.7,
        straight_through_lower=0.68,
        wrong=wrong,
        risk=wrong / 700,
        risk_upper=0.00131,
        wrong_policy=wrong,
        wrong_orders=0,
        wrong_values=0,
        wrong_booking=0,
        euros_wrong=Decimal(0),
        euros_approved=Decimal("1234.00"),
    )
    run = results.Run.model_construct(rehearsal=False)
    return confirm.H1.model_construct(run=run, stops=(stop,), verdict="supported")


def test_a_bound_is_rounded_up_the_same_way_in_figures_and_text() -> None:
    assert figures.at_most(0.00131) == "0.14%"
    title = figures.through_vs_wrong(first_version(wrong=0), None).title
    assert "at most 0.14% of them wrongly" in title
    assert "at most 0.14%" in figures.approved(first_version(wrong=0), None).svg


def test_the_three_colours_keep_one_meaning() -> None:
    ours = figures.Ends("ours", posted=60, held_or_asked=30, other=0, doubled=0, asked=10)
    loop = figures.Ends("loop", posted=50, held_or_asked=10, other=30, doubled=30)
    drawn = figures.booked_twice([ours, loop])
    for kind, label in (("s1", "posted once"), ("s3", "to a person"), ("s2", "booked twice")):
        assert f'class="{kind}"><title>{label}</title>' in drawn.svg
    approved = figures.approved(first_version(wrong=7), None).svg
    assert 'class="s1"><title>700 approved without a person</title>' in approved
    assert 'class="s2"><title>of these wrong: 7 (at most 0.14%)</title>' in approved
    assert 'class="s3"><title>300 to a person</title>' in approved


def test_initials_are_written_in_capitals() -> None:
    stop = confirm.ProblemStop.model_construct(
        alpha=Decimal("0.01"),
        threshold=1,
        miss_by_kind={"unknown_vat_id_in_xml": confirm.Missed(approved=1, invoices=10, upper=0.4)},
    )
    found = confirm.Problems.model_construct(stops=(stop,))
    assert "unknown VAT ID in XML" in figures.miss_rates(found).svg
