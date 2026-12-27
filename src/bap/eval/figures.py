"""The four figures of the report as SVG: light and dark, no script, the same bytes for the same
numbers. The canvas is 390 units wide, so a phone shows the text at about its own size.
"""

import math
import textwrap
from collections.abc import Sequence
from dataclasses import dataclass
from html import escape

from bap.eval import confirm
from bap.risk.bounds import lower, upper

WIDTH = 390
_SHOWN_WIDTH = 520
_LEFT, _RIGHT = 46, 16
_REHEARSAL = "Rehearsal on dev, not evidence"
BASELINES = {
    "a": "no check failed",
    "b": "a model answers approve or hold",
    "c": "the confidence a model states",
    "d": "logistic regression on the checks",
}

# Slots 1 to 3 and the inks of the reference palette of the dataviz method, per surface.
_LIGHT = {
    "surface": "#ffffff",
    "ink": "#191919",
    "muted": "#666666",
    "grid": "#e5e5e5",
    "s1": "#257de0",
    "s2": "#f47230",
    "s3": "#00b894",
}
_DARK = {
    "surface": "#191919",
    "ink": "#efefef",
    "muted": "#9c9c9c",
    "grid": "#333333",
    "s1": "#338ced",
    "s2": "#e76624",
    "s3": "#00a888",
}


def _rules(colours: dict[str, str]) -> str:
    c = colours
    return (
        f".bg{{fill:{c['surface']}}}.ink{{fill:{c['ink']}}}.muted{{fill:{c['muted']}}}"
        f".grid{{stroke:{c['grid']}}}.ring{{stroke:{c['surface']}}}"
        + "".join(f".{s}{{fill:{c[s]}}}.{s}-line{{stroke:{c[s]}}}" for s in ("s1", "s2", "s3"))
    )


_STYLE = (
    "text{font:12px system-ui,-apple-system,'Segoe UI',Helvetica,Arial,sans-serif}"
    ".title{font-size:14px;font-weight:600}.small{font-size:11px}.strong{font-weight:600}"
    + _rules(_LIGHT)
    + "@media (prefers-color-scheme:dark){"
    + _rules(_DARK)
    + "}"
)


@dataclass(frozen=True)
class Figure:
    title: str
    """The finding, set by a rule from the numbers."""
    svg: str


class _Canvas:
    def __init__(self, title: str, rehearsal: bool) -> None:
        self.title = title
        self.parts: list[str] = []
        self.y = 8.0
        if rehearsal:
            self.line_of_text(_REHEARSAL, "ink strong")
        self.paragraph(title, "ink title", width=50, step=18)
        self.y += 6

    def add(self, element: str) -> None:
        self.parts.append(element)

    def text(self, x: float, y: float, content: str, kind: str, anchor: str = "start") -> None:
        self.add(
            f'<text x="{x:.1f}" y="{y:.1f}" class="{kind}" text-anchor="{anchor}">'
            f"{escape(content)}</text>"
        )

    def line_of_text(self, content: str, kind: str, step: float = 16) -> None:
        self.y += step
        self.text(12, self.y, content, kind)

    def paragraph(self, content: str, kind: str, *, width: int = 62, step: float = 15) -> None:
        for part in textwrap.wrap(content, width):
            self.line_of_text(part, kind, step)

    def line(self, x1: float, y1: float, x2: float, y2: float, kind: str, extra: str = "") -> None:
        self.add(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" class="{kind}"{extra}/>'
        )

    def dot(self, x: float, y: float, kind: str, tip: str, radius: float = 4.5) -> None:
        self.add(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{radius}" class="{kind} ring" '
            f'stroke-width="1.5"><title>{escape(tip)}</title></circle>'
        )

    def bar(self, x: float, y: float, width: float, height: float, kind: str, tip: str) -> None:
        self.add(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{width:.1f}" height="{height:.1f}" rx="2" '
            f'class="{kind}"><title>{escape(tip)}</title></rect>'
        )

    def done(self) -> Figure:
        height = math.ceil(self.y + 14)
        shown = round(height * _SHOWN_WIDTH / WIDTH)
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height}" '
            f'width="{_SHOWN_WIDTH}" height="{shown}" role="img">\n'
            f"<title>{escape(self.title)}</title>\n<style>{_STYLE}</style>\n"
            f'<rect class="bg" width="{WIDTH}" height="{height}"/>\n'
            + "\n".join(self.parts)
            + "\n</svg>\n"
        )
        return Figure(self.title, svg)


def _top(value: float) -> float:
    """The next round number at or above ``value``: the end of an axis."""
    scale = 10 ** math.floor(math.log10(value))
    return next(step * scale for step in (1, 2, 2.5, 4, 5, 10) if step * scale >= value * 0.999)


def _percent(share: float) -> str:
    return f"{share * 100:.1f}".removesuffix(".0") + "%"


def _share_up(share: float) -> str:
    """A bound as it is written: never below what was measured."""
    return _percent(math.ceil(share * 1000 - 1e-9) / 1000)


class _Scale:
    def __init__(self, low: float, high: float, start: float, end: float) -> None:
        self.low, self.high, self.start, self.end = low, high, start, end

    def __call__(self, value: float) -> float:
        return self.start + (value - self.low) / (self.high - self.low) * (self.end - self.start)


# --- 1: the share that goes through against wrong approvals -------------------------------------


@dataclass(frozen=True)
class _Point:
    through: float
    wrong: float
    name: str


def _together(points: Sequence[_Point]) -> list[tuple[_Point, list[str]]]:
    """Points that lie on each other are drawn once, with all their names."""
    found: dict[tuple[float, float], tuple[_Point, list[str]]] = {}
    for point in points:
        key = (round(point.through, 3), round(point.wrong, 4))
        found.setdefault(key, (point, []))[1].append(point.name)
    return list(found.values())


def through_vs_wrong(h1: confirm.H1, h2: confirm.H2 | None, *, rehearsal: bool = False) -> Figure:
    main = h1.stops[0]
    if h1.verdict == "insufficient evidence":
        title = "No threshold was certified at the 1% stop: nothing goes through alone there"
    else:
        assert main.risk_upper is not None
        found = (
            f"{_percent(main.straight_through)} go through alone, "
            f"at most {_share_up(main.risk_upper)} of them wrongly"
        )
        if h1.verdict == "supported":
            title = found
        else:
            title = f"{found}: short of half with at most 1% wrong"
    stops = [s for s in h1.stops if s.threshold is not None]
    baselines: list[_Point] = []
    if h2 and h2.comparison.approvals:
        n = h2.comparison.approvals
        baselines = [
            _Point(main.straight_through, rule.wrong / n, f"({name})")
            for name, rule in sorted(h2.comparison.as_is.items())
        ]
    highest = max([s.risk_upper or 0.0 for s in stops] + [p.wrong for p in baselines] + [0.0115])
    canvas = _Canvas(title, rehearsal)
    canvas.line_of_text("Wrong approvals among those approved", "muted small", 14)
    top, bottom = canvas.y + 12, canvas.y + 232
    x = _Scale(0, 1, _LEFT, WIDTH - _RIGHT)
    y = _Scale(0, _top(highest * 1.1), bottom, top)
    for i in range(6):
        value = y.high * i / 5
        canvas.line(_LEFT, y(value), WIDTH - _RIGHT, y(value), "grid")
        canvas.text(_LEFT - 6, y(value) + 4, _percent(value), "muted small", "end")
    for i in range(5):
        canvas.text(x(i / 4), bottom + 16, f"{i * 25}%", "muted small", "middle")
    dashed = ' stroke-dasharray="4 3" stroke-width="1" style="opacity:.8"'
    canvas.line(x(0.5), top, x(0.5), bottom, "s3-line", dashed)
    canvas.text(x(0.5) - 4, top + 10, "bar: half", "muted small", "end")
    canvas.line(_LEFT, y(0.01), WIDTH - _RIGHT, y(0.01), "s3-line", dashed)
    canvas.text(_LEFT + 4, y(0.01) - 4, "bar: 1% wrong", "muted small")

    for point, names in _together(baselines):
        tip = f"{', '.join(names)}: {_percent(point.wrong)} wrong at {_percent(point.through)}"
        canvas.dot(x(point.through), y(point.wrong), "s2", tip, 7)
    ours = [_Point(s.straight_through, s.risk, f"{_percent(float(s.alpha))}") for s in stops]
    for stop in stops:
        assert stop.risk_upper is not None or stop.approvals == 0
        at = x(stop.straight_through)
        bound = y(stop.risk_upper or 0.0)
        canvas.line(at, y(stop.risk), at, bound, "s1-line", ' stroke-width="2"')
        canvas.line(at - 5, bound, at + 5, bound, "s1-line", ' stroke-width="2"')
    for point, names in _together(ours):
        tip = f"our rule, stop {', '.join(names)}: {_percent(point.wrong)} wrong"
        canvas.dot(x(point.through), y(point.wrong), "s1", tip)
    highest_bound = max((s.risk_upper or 0.0 for s in stops), default=0.0)
    taken = min(y(highest_bound), y(0.01)) - 22
    for point, names in sorted(_together(ours), key=lambda p: -p[0].through):
        label = f"stop {', '.join(names)}"
        canvas.text(x(point.through) - 8, taken, label, "ink small strong", "end")
        taken -= 13
    taken = bottom - 2
    for point, names in sorted(_together(baselines), key=lambda p: p[0].wrong):
        taken = min(taken, y(point.wrong) + 4)
        right = point.through < 0.85
        canvas.text(
            x(point.through) + (11 if right else -11),
            taken,
            " ".join(names),
            "ink small",
            "start" if right else "end",
        )
        taken -= 13
    canvas.y = bottom + 20
    canvas.line_of_text("Invoices that go through without a person", "muted small", 14)
    canvas.y += 8
    canvas.dot(17, canvas.y + 12, "s1", "our rule")
    canvas.text(28, canvas.y + 16, "our rule, with its 95% upper bound", "ink small")
    canvas.y += 16
    if baselines:
        canvas.dot(17, canvas.y + 12, "s2", "simpler rules")
        canvas.text(28, canvas.y + 16, "simpler rules, as many approvals as stop 1%", "ink small")
        canvas.y += 18
        for name in sorted(h2.comparison.as_is if h2 else ()):
            canvas.line_of_text(f"({name}) {BASELINES.get(name, name)}", "muted small", 14)
    for stop in h1.stops:
        if stop.threshold is None:
            alpha = _percent(float(stop.alpha))
            canvas.line_of_text(f"Stop {alpha}: no threshold certified", "muted small", 14)
    return canvas.done()


# --- 2: the miss rate per kind of problem --------------------------------------------------------


def miss_rates(problems: confirm.Problems, *, rehearsal: bool = False) -> Figure:
    stop = problems.stops[0]
    kinds = sorted(stop.miss_by_kind.items(), key=lambda k: (-k[1].approved / k[1].invoices, k[0]))
    total = sum(m.approved for _, m in kinds)
    if stop.threshold is None:
        title = "No threshold at the 1% stop, so no invoice with a problem can be approved"
    elif total == 0:
        title = f"No invoice with a problem was approved, in any of {len(kinds)} kinds"
    else:
        name, worst = kinds[0]
        title = (
            f"{total} invoices with a problem were approved, most often "
            f"{name.replace('_', ' ')} ({_percent(worst.approved / worst.invoices)})"
        )
    canvas = _Canvas(title, rehearsal)
    intervals = [
        (name, m, lower(m.approved, m.invoices, 0.975), upper(m.approved, m.invoices, 0.975))
        for name, m in kinds
    ]
    x = _Scale(0, _top(max(high for *_, high in intervals)), 14, WIDTH - 90)
    canvas.paragraph("Share approved at the 1% stop, with the exact 95% interval", "muted small")
    canvas.y += 6
    for name, missed, low, high in intervals:
        canvas.line_of_text(name.replace("_", " "), "ink small", 17)
        canvas.y += 9
        share = missed.approved / missed.invoices
        canvas.line(x(0), canvas.y, x(x.high), canvas.y, "grid")
        canvas.line(x(low), canvas.y, x(high), canvas.y, "s1-line", ' stroke-width="3"')
        canvas.dot(x(share), canvas.y, "s1", f"{name}: {_percent(share)}", 4)
        label = f"{missed.approved} of {missed.invoices}"
        canvas.text(WIDTH - 12, canvas.y + 4, label, "muted small", "end")
    canvas.y += 6
    for i in range(3):
        value = x.high * i / 2
        canvas.text(x(value), canvas.y + 12, _percent(value), "muted small", "middle")
    canvas.y += 14
    return canvas.done()


# --- 3: the fault matrix -----------------------------------------------------------------------


@dataclass(frozen=True)
class Ends:
    """How the runs of one system ended: the runs in which the fault struck, and every bad one."""

    name: str
    posted: int
    held_or_asked: int
    other: int
    doubled: int

    @property
    def runs(self) -> int:
        return self.posted + self.held_or_asked + self.other


_SEGMENTS = (
    ("s1", "posted once"),
    ("s3", "held, or a question to a person"),
    ("s2", "any other end, booked twice among them"),
)


def fault_matrix(systems: Sequence[Ends], *, rehearsal: bool = False) -> Figure:
    ours = systems[0]
    loops = ", ".join(f"{s.name} {s.doubled}" for s in systems[1:])
    if ours.doubled == 0:
        title = f"Under {ours.runs} faulted runs the {ours.name} booked nothing twice"
    else:
        title = (
            f"The {ours.name} booked {ours.doubled} of {ours.runs} faulted runs twice or wrongly"
        )
    if loops:
        title += f"; booked twice or wrongly by the loops: {loops}"
    canvas = _Canvas(title, rehearsal)
    for kind, label in _SEGMENTS:
        canvas.y += 16
        canvas.bar(12, canvas.y - 9, 10, 10, kind, label)
        canvas.text(28, canvas.y, label, "ink small")
    canvas.y += 6
    for system in systems:
        canvas.line_of_text(f"{system.name}: {system.runs} runs", "ink strong", 22)
        canvas.y += 6
        at, full = 12.0, WIDTH - 24
        for (kind, label), count in zip(
            _SEGMENTS, (system.posted, system.held_or_asked, system.other), strict=True
        ):
            if not count:
                continue
            width = full * count / system.runs
            canvas.bar(at, canvas.y, max(width - 2, 1), 16, kind, f"{label}: {count}")
            at += width
        canvas.y += 17
        canvas.line_of_text(
            f"{system.posted} posted once, {system.held_or_asked} held or asked, "
            f"{system.other} other",
            "muted small",
        )
        canvas.line_of_text(f"{system.doubled} booked twice or wrongly", "ink small")
    return canvas.done()


# --- 4: cost against quality by model ------------------------------------------------------------


@dataclass(frozen=True)
class Reading:
    """One model and arm on the same dev invoices."""

    model: str
    arm: str
    invoices: int
    right: float
    """Share of invoices with every field that the checks read right."""
    error: float
    """Standard error of ``right``."""
    usd_per_1000: float


ARMS = {"llm-text": ("s1", "files with a text layer"), "llm-vision": ("s2", "scans")}


def model_name(model: str) -> str:
    """``claude-haiku-5-5`` is ``Haiku``."""
    parts = model.split("-")
    return (parts[1] if len(parts) > 1 else model).capitalize()


def cost_quality(readings: Sequence[Reading], *, rehearsal: bool = False) -> Figure:
    models = sorted({r.model for r in readings})
    total = {m: sum(r.invoices for r in readings if r.model == m) for m in models}
    right = {
        m: sum(r.right * r.invoices for r in readings if r.model == m) / total[m] for m in models
    }
    cost = {
        m: sum(r.usd_per_1000 * r.invoices for r in readings if r.model == m) / total[m]
        for m in models
    }
    cheapest = min(models, key=lambda m: (cost[m], m))
    best = max(models, key=lambda m: (right[m], -cost[m]))
    if best == cheapest:
        title = f"{model_name(best)} is the cheapest model and reads best"
    else:
        title = (
            f"{model_name(best)} reads {_percent(right[best])} of invoices right against "
            f"{_percent(right[cheapest])} for {model_name(cheapest)}, "
            f"at {cost[best] / cost[cheapest]:.0f} times the cost"
        )
    canvas = _Canvas(title, rehearsal)
    canvas.line_of_text("Invoices read right in every field that counts (dev)", "muted small", 14)
    top, bottom = canvas.y + 12, canvas.y + 222
    lows = min(r.right - 2 * r.error for r in readings)
    floor = math.floor(lows * 10) / 10
    y = _Scale(floor, 1.0, bottom, top)
    low_cost = math.log10(min(r.usd_per_1000 for r in readings) / 2)
    high_cost = math.log10(max(r.usd_per_1000 for r in readings) * 2.5)
    x = _Scale(low_cost, high_cost, _LEFT, WIDTH - _RIGHT)
    for i in range(round((1 - floor) * 10) + 1):
        value = floor + i / 10
        canvas.line(_LEFT, y(value), WIDTH - _RIGHT, y(value), "grid")
        canvas.text(_LEFT - 6, y(value) + 4, f"{value * 100:.0f}%", "muted small", "end")
    for tick in (0.1, 0.3, 1, 3, 10, 30, 100):
        if low_cost <= math.log10(tick) <= high_cost:
            canvas.text(x(math.log10(tick)), bottom + 16, f"${tick:g}", "muted small", "middle")
    for reading in sorted(readings, key=lambda r: (r.arm, r.usd_per_1000)):
        kind = ARMS[reading.arm][0]
        at = x(math.log10(reading.usd_per_1000))
        high = min(reading.right + 2 * reading.error, 1.0)
        canvas.line(at, y(high), at, y(reading.right - 2 * reading.error), f"{kind}-line")
        tip = f"{reading.model}, {reading.arm}: {_percent(reading.right)}"
        canvas.dot(at, y(reading.right), kind, tip)
        # a neighbour close on the right takes the place of the label
        crowded = any(
            r.arm == reading.arm and 0 < x(math.log10(r.usd_per_1000)) - at < 70 for r in readings
        )
        place, anchor = (at - 8, "end") if crowded else (at + 8, "start")
        label = model_name(reading.model)
        canvas.text(place, y(reading.right) + 4, label, "ink small", anchor)
    canvas.y = bottom + 20
    canvas.line_of_text("USD per 1,000 invoices in a batch, log scale", "muted small", 14)
    canvas.y += 6
    for arm in sorted({r.arm for r in readings}):
        kind, label = ARMS[arm]
        n = max(r.invoices for r in readings if r.arm == arm)
        canvas.y += 16
        canvas.dot(17, canvas.y - 4, kind, label)
        canvas.text(28, canvas.y, f"{label} ({n} invoices)", "ink small")
    canvas.line_of_text("Lines: two standard errors to each side", "muted small")
    return canvas.done()
