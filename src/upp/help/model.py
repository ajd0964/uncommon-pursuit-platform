"""What a process chart is made of (decision 0078).

A Flow names who acts (lanes), what they do (steps) and the order (arrows). Every step that
the platform performs or records names the function that does it, `module:function` under
`upp`, and the tests import each one, so a chart cannot outlive the code it describes.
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
    does: str = ""  # one sentence for the steps table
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


def step(id, lane, text, code="", does="", col=None, num=""):
    return Step(id, lane, text, "step", code, does, col, num)


def ask(id, lane, text, code="", does="", col=None, num=""):
    return Step(id, lane, text, "decision", code, does, col, num)
