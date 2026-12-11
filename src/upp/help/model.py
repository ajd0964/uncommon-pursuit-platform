"""What a process chart is made of (decision 0080).

A Flow names who acts (lanes), what they do (steps) and the order (arrows). Every step that
the platform performs or records names the function that does it, `module:function` under
`upp`, and the tests import each one, so a chart cannot outlive the code it describes.
The words for each step, and the rest of the manual's procedure unit, live in units.py.
Steps are numbered in the order they are written; starts, ends and decisions carry no
number unless one is given (a decision that is itself a stage, or two lanes doing the same
stage). `col` places a step in a column of its own choosing; left out, a step takes the
column after the one before it."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Step:
    id: str
    lane: str
    text: str
    kind: str = "step"  # start, step, decision, end
    code: str = ""  # module:function under upp
    does: str = ""  # its sentence in field language, filled from units.py
    col: int | None = None
    num: str = ""


@dataclass(frozen=True)
class Arrow:
    source: str
    target: str
    label: str = ""


@dataclass(frozen=True)
class Flow:
    key: str
    name: str
    group: str
    feature: str  # the catalog feature whose View opens this chart
    screen: str  # where the work is done
    summary: str
    lanes: tuple[str, ...]
    steps: tuple[Step, ...]
    arrows: tuple[Arrow, ...]
    rules: tuple[str, ...] = ()
    basis: tuple[str, ...] = ()  # decisions and canon sections
    related: tuple[str, ...] = field(default_factory=tuple)


def flow(
    key, name, group, feature, screen, summary, lanes, steps, arrows, rules=(), basis=(), related=()
):
    n = 0
    numbered = []
    for s in steps:
        if s.num:  # a number set by hand (two lanes doing the same stage) sets the count
            n = int(s.num) if s.num.isdigit() else n
        elif s.kind == "step":
            n += 1
            s = Step(s.id, s.lane, s.text, s.kind, s.code, s.does, s.col, str(n))
        numbered.append(s)
    return Flow(
        key,
        name,
        group,
        feature,
        screen,
        summary,
        tuple(lanes),
        tuple(numbered),
        tuple(Arrow(*a) for a in arrows),
        tuple(rules),
        tuple(basis),
        tuple(related),
    )


def start(id, lane, text, col=None):
    return Step(id, lane, text, "start", col=col)


def end(id, lane, text, col=None):
    return Step(id, lane, text, "end", col=col)


def step(id, lane, text, code="", col=None, num=""):
    return Step(id, lane, text, "step", code, "", col, num)


def ask(id, lane, text, code="", col=None, num=""):
    return Step(id, lane, text, "decision", code, "", col, num)


def part(f: Flow, key: str, name: str, ids, lanes, lead_in=None, lead_out=None) -> Flow:
    """A piece of a chart too wide for the printed page, cut at a stage. Arrows that come in
    from outside the piece start at `lead_in` (lane, text); arrows that leave it end at
    `lead_out` (lane, text). The steps keep their numbers and words."""
    # each step keeps its place relative to the others; empty rows close up
    where, col = {}, -1
    for s in f.steps:
        col = s.col if s.col is not None else col + 1
        where[s.id] = col
    keep = [s for s in f.steps if s.id in ids]
    rank = {c: i + (1 if lead_in else 0) for i, c in enumerate(sorted({where[s.id] for s in keep}))}
    steps = [
        Step(s.id, s.lane, s.text, s.kind, s.code, s.does, rank[where[s.id]], s.num) for s in keep
    ]
    arrows, seen = [], set()
    for a in f.arrows:
        src, tgt = a.source in ids, a.target in ids
        if src and tgt:
            arrows.append(a)
        elif tgt and lead_in and ("in", a.target) not in seen:
            seen.add(("in", a.target))
            arrows.append(Arrow("_in", a.target, ""))
        elif src and lead_out:
            arrows.append(Arrow(a.source, "_out", a.label))
    if lead_in:
        steps.insert(0, Step("_in", lead_in[0], lead_in[1], "start", col=0))
    if lead_out:
        last = max(rank.values()) + 1
        steps.append(Step("_out", lead_out[0], lead_out[1], "end", col=last))
    return Flow(
        key,
        name,
        f.group,
        f.feature,
        f.screen,
        f.summary,
        tuple(lanes),
        tuple(steps),
        tuple(arrows),
        f.rules,
        f.basis,
        f.related,
    )
