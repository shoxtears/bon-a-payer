import importlib
from collections import Counter
from dataclasses import replace
from functools import cache

import pytest

from bap.contracts import AdjustmentKind, FileFormat, History
from bap.foundry import CLEAN, generate, oracle
from bap.foundry.render import content, render
from bap.foundry.render.xml import cii, ubl
from bap.foundry.spec import UNSEEN_KINDS, UNUSUAL_WORDING, Spec
from bap.foundry.unseen import (
    NO_XML,
    ORDINARY,
    ORDINARY_WORDINGS,
    WORDINGS,
    Unseen,
    kind_of,
    look_of,
)
from tests.foundry.test_render import (
    assert_page_shows,
    assert_text_is_clear,
    business_rules,  # noqa: F401  # pyright: ignore[reportUnusedImport]  (fixture)
    failed_rules,
    page_text,
    squeeze,
)

facturx = importlib.import_module("facturx")  # the library has no types


@cache
def histories(name: str) -> tuple[History, ...]:
    spec = {"kinds": UNSEEN_KINDS, "wording": UNUSUAL_WORDING}[name]
    return tuple(generate(seed, spec) for seed in range(500))


def wording(history: History) -> str:
    return next(t for t in history.tags if t.startswith("wording:"))


def one_of_each(name: str) -> list[History]:
    """One history per wording and file format."""
    found = {(wording(h), h.file_format): h for h in histories(name)}
    return [found[key] for key in sorted(found)]


@pytest.mark.parametrize("spec", [UNSEEN_KINDS, UNUSUAL_WORDING])
def test_same_seed_same_bytes(spec: Spec) -> None:
    for seed in range(20):
        first, second = generate(seed, spec), generate(seed, spec)
        assert first == second
        assert render(first).content == render(second).content


def test_the_kinds_come_in_turn() -> None:
    kinds = list(Unseen)
    assert len(kinds) == 5
    for history in histories("kinds"):
        assert kind_of(history) == kinds[history.seed % 5]


def test_each_wording_occurs() -> None:
    drawn = Counter(wording(h) for h in histories("kinds"))
    assert set(drawn) == {
        f"wording:{k}:{i}" for k, looks in WORDINGS.items() for i in range(len(looks))
    }
    assert all(len(looks) >= 4 for looks in WORDINGS.values())
    drawn = Counter(wording(h) for h in histories("wording"))
    assert set(drawn) == {f"wording:{ORDINARY}:{i}" for i in range(len(ORDINARY_WORDINGS))}
    assert len({repr(look) for look in ORDINARY_WORDINGS}) == len(ORDINARY_WORDINGS) >= 12


def test_only_r10_holds_the_kinds() -> None:
    for history in histories("kinds"):
        truth = oracle(history)
        assert truth.broken_rules == ("R10",), (history.seed, truth)
        assert truth.problems == (kind_of(history),)


def test_unusual_wording_may_be_approved() -> None:
    charged = 0
    for history in histories("wording"):
        truth = oracle(history)
        assert truth.should_approve, (history.seed, truth)
        doc = history.page or history.xml
        look = look_of(history)
        assert doc
        assert look
        charged += any(a.label.value == look.charge for a in doc.adjustments)
    assert charged > 100


def shown_on_the_page(history: History) -> list[str]:
    look = look_of(history)
    assert look
    assert history.page
    assert history.page.issue_date.value
    text = squeeze(page_text(render(history)))
    day = next(
        (
            d
            for d in ("%d/%m/%Y", "%d.%m.%y", "%Y-%m-%d")
            if f"{history.page.issue_date.value:{d}}" in text
        ),
        None,
    )
    written = [look.title, look.sign, look.stamp, *(look.settled or ()), *look.words.values()]
    mentions = [*look.top, *look.bottom]
    if day:
        mentions = content.mentions(
            history, tuple(mentions), f"{history.page.issue_date.value:{day}}"
        )
    else:  # a date in words: compare up to it
        mentions = [m.split("{")[0] for m in mentions]
    return [w for w in (*written, *mentions) if squeeze(w) not in text]


@pytest.mark.parametrize("name", ["kinds", "wording"])
def test_the_evidence_is_on_the_page(name: str) -> None:
    for history in one_of_each(name):
        if history.file_format in (FileFormat.UBL, FileFormat.SCAN):
            if history.page is None:
                continue
            history = history.model_copy(update={"file_format": FileFormat.PDF, "xml": None})
        # A label of a column or a row that this layout does not have is not shown.
        missing = shown_on_the_page(history)
        look = look_of(history)
        assert look
        assert not set(missing) - (set(look.words.values()) - {look.words.get("gross")}), (
            wording(history),
            history.layout,
            missing,
        )
        assert_page_shows(history)


@pytest.mark.parametrize("name", ["kinds", "wording"])
def test_the_evidence_is_in_the_xml(name: str, business_rules: dict[str, object]) -> None:  # noqa: F811
    checked: set[str] = set()
    for history in one_of_each(name):
        if history.xml is None:
            continue
        look = look_of(history)
        assert look
        assert history.xml.issue_date.value
        if history.file_format is FileFormat.UBL:
            xml, syntax = ubl(history), "ubl"
            facturx.xml_check_xsd(xml, flavor="ubl-2.1", level="invoice")
            code, prepaid = f"InvoiceTypeCode>{look.type_code}<", "PrepaidAmount"
        else:
            xml, syntax = cii(history), "cii"
            facturx.xml_check_xsd(xml, flavor="factur-x", level="en16931")
            code, prepaid = f"TypeCode>{look.type_code}<", "TotalPrepaidAmount"
        assert not failed_rules(business_rules, syntax, xml), wording(history)
        text = xml.decode()
        assert code in text
        assert (prepaid in text) == bool(look.settled)
        day = f"{history.xml.issue_date.value:%d/%m/%Y}"
        for mention in content.mentions(history, (*look.top, *look.bottom), day):
            assert mention.replace("&", "&amp;") in text, wording(history)
        if kind := kind_of(history):
            # The XML alone shows it: a mention or a type of its own.
            assert look.top or look.bottom or look.stamp or look.type_code != "380", kind
        checked.add(wording(history))
    expected = {wording(h) for h in histories(name) if kind_of(h) not in NO_XML}
    assert checked == expected


def test_kinds_without_xml_have_none() -> None:
    for history in histories("kinds"):
        if kind_of(history) in NO_XML:
            assert history.file_format in (FileFormat.PDF, FileFormat.SCAN)
            assert history.xml is None
            assert history.page


@pytest.mark.parametrize("layout", [f"L{i:02d}" for i in range(1, 12)])
def test_nothing_overlaps(layout: str) -> None:
    for name in ("kinds", "wording"):
        found = {wording(h): h for h in histories(name) if h.page}
        for history in found.values():
            page = history.model_copy(
                update={"layout": layout, "file_format": FileFormat.PDF, "xml": None}
            )
            assert_text_is_clear(page)


def test_one_charge_under_an_unusual_name() -> None:
    """A second charge under another name would read as the same service billed twice."""
    merged = 0
    for history in histories("wording"):
        look = look_of(history)
        doc = history.page or history.xml
        assert look
        assert doc
        labels = [a.label.value for a in doc.adjustments if a.kind is AdjustmentKind.CHARGE]
        if look.charge in labels:
            assert labels == [look.charge], history.seed
            before = generate(history.seed, CLEAN)
            old = before.page or before.xml
            assert old
            merged += sum(a.kind is AdjustmentKind.CHARGE for a in old.adjustments) > 1
    assert merged


def test_the_distributions() -> None:
    assert replace(UNUSUAL_WORDING, unusual_wording=False, extra_charge=CLEAN.extra_charge) == CLEAN
