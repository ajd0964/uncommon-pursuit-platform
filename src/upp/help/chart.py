"""Swimlane flowcharts drawn from a process's own definition (decision 0080).

A chart is data first: lanes (who acts), steps (what they do, each tied to the function in
the code that does it) and arrows between them. This module lays the chart out and routes
every arrow on a grid of right angles, choosing for each the path that crosses no step, runs
along no other arrow and turns the fewest times. It then writes the chart as SVG in one of
two looks:

- `app`: classes only, styled by console.css, so the chart sits inside the console under
  its content security policy (no inline styles) and follows the console's type and colour.
- `ofs`: presentation attributes at the Operational Formatting Standard's diagram values
  (Section 13: white boxes with a 0.75 pt Dark Blue border, a 1 pt Dark Blue decision box,
  a 0.75 pt Medium Gray outcome box, 9 pt Noir text, 0.75 pt Medium Gray connectors with one
  arrowhead, 8 pt italic Medium Gray branch labels), for the user manual.

`problems()` reports any arrow that crosses a step or a label that sits on a step; the tests
hold every chart on the platform to none.
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass, field
from html import escape
from itertools import product

LABEL_W = 132  # the lane label column
COL_W = 172
LANE_H = 112
BOX_W, BOX_H = 132, 60
DEC_W, DEC_H = 146, 80
END_W, END_H = 124, 40
STUB = 12  # every arrow leaves and enters a box straight, for at least this far
PAD = 8  # how close an arrow may pass a box it does not touch
# Top to bottom, for print: lanes are columns and the steps run down the page. Four lanes
# and their gutters are 624 px, the 6.5 inch measure at 96 px to the inch, so 9 pt prints
# at 9 pt.
LANE_W = 144
GUTTER = 24  # room outside the first and last lane for an arrow that runs back up
HEAD_H = 52
ROW_GAP = 24  # between one row's tallest box and the next row: two straight stubs
DOWN_DEC_W, DOWN_DEC_H = 136, 84
DOWN_BOX_W = 126

KINDS = ("start", "step", "decision", "end")


@dataclass(frozen=True)
class Box:
    id: str
    kind: str
    lane: int
    col: int
    cx: float
    cy: float
    w: float
    h: float
    text: str
    num: str = ""

    def rect(self, pad: float = 0) -> tuple[float, float, float, float]:
        return (
            self.cx - self.w / 2 - pad,
            self.cy - self.h / 2 - pad,
            self.cx + self.w / 2 + pad,
            self.cy + self.h / 2 + pad,
        )

    def port(self, side: str) -> tuple[float, float]:
        return {
            "r": (self.cx + self.w / 2, self.cy),
            "l": (self.cx - self.w / 2, self.cy),
            "t": (self.cx, self.cy - self.h / 2),
            "b": (self.cx, self.cy + self.h / 2),
        }[side]


@dataclass
class Layout:
    lanes: tuple[str, ...]
    boxes: dict[str, Box]
    arrows: list[dict] = field(default_factory=list)  # {points, label, label_at}
    width: float = 0
    height: float = 0
    down: bool = False


_OUT = {"r": (1, 0), "l": (-1, 0), "t": (0, -1), "b": (0, 1)}


def _seg_hits_rect(a, b, r) -> bool:
    (x1, y1), (x2, y2) = a, b
    rx1, ry1, rx2, ry2 = r
    if abs(y1 - y2) < 0.01:  # horizontal
        lo, hi = sorted((x1, x2))
        return ry1 < y1 < ry2 and lo < rx2 and hi > rx1
    lo, hi = sorted((y1, y2))
    return rx1 < x1 < rx2 and lo < ry2 and hi > ry1


def _overlap(a, b, c, d) -> float:
    """Length two axis-aligned segments run along each other (within 3 px)."""
    if abs(a[1] - b[1]) < 0.01 and abs(c[1] - d[1]) < 0.01 and abs(a[1] - c[1]) < 3:
        lo = max(min(a[0], b[0]), min(c[0], d[0]))
        hi = min(max(a[0], b[0]), max(c[0], d[0]))
        return max(0.0, hi - lo)
    if abs(a[0] - b[0]) < 0.01 and abs(c[0] - d[0]) < 0.01 and abs(a[0] - c[0]) < 3:
        lo = max(min(a[1], b[1]), min(c[1], d[1]))
        hi = min(max(a[1], b[1]), max(c[1], d[1]))
        return max(0.0, hi - lo)
    return 0.0


def _crosses(a, b, c, d) -> bool:
    h1, h2 = abs(a[1] - b[1]) < 0.01, abs(c[1] - d[1]) < 0.01
    if h1 == h2:
        return False
    (h, v) = ((a, b), (c, d)) if h1 else ((c, d), (a, b))
    x = v[0][0]
    y = h[0][1]
    return min(h[0][0], h[1][0]) < x < max(h[0][0], h[1][0]) and min(v[0][1], v[1][1]) < y < max(
        v[0][1], v[1][1]
    )


def _simplify(pts):
    out = [pts[0]]
    for p in pts[1:]:
        if abs(p[0] - out[-1][0]) < 0.01 and abs(p[1] - out[-1][1]) < 0.01:
            continue
        out.append(p)
    i = 1
    while i < len(out) - 1:
        a, b, c = out[i - 1], out[i], out[i + 1]
        if (abs(a[0] - b[0]) < 0.01 and abs(b[0] - c[0]) < 0.01) or (
            abs(a[1] - b[1]) < 0.01 and abs(b[1] - c[1]) < 0.01
        ):
            out.pop(i)
        else:
            i += 1
    return out


def _candidates(s: Box, t: Box, xs, ys):
    for sa, sb in product("rlbt", repeat=2):
        p1, p2 = s.port(sa), t.port(sb)
        d1, d2 = _OUT[sa], _OUT[sb]
        q1 = (p1[0] + d1[0] * STUB, p1[1] + d1[1] * STUB)
        q2 = (p2[0] + d2[0] * STUB, p2[1] + d2[1] * STUB)
        shapes = [[(q1[0], q2[1])], [(q2[0], q1[1])]]
        for x in xs:
            shapes.append([(x, q1[1]), (x, q2[1])])
        for y in ys:
            shapes.append([(q1[0], y), (q2[0], y)])
        for mid in shapes:
            pts = _simplify([p1, q1, *mid, q2, p2])
            # every turn is a right angle, and the arrow leaves and enters straight
            ok = all(
                abs(pts[i][0] - pts[i + 1][0]) < 0.01 or abs(pts[i][1] - pts[i + 1][1]) < 0.01
                for i in range(len(pts) - 1)
            )
            if not ok:
                continue
            first, last = (pts[0], pts[1]), (pts[-2], pts[-1])
            if (first[1][0] - first[0][0]) * d1[0] < 0 or (first[1][1] - first[0][1]) * d1[1] < 0:
                continue
            if (last[0][0] - last[1][0]) * d2[0] < 0 or (last[0][1] - last[1][1]) * d2[1] < 0:
                continue
            yield sa, sb, pts


def _cost(pts, s: Box, t: Box, boxes, placed, sides_used, ends=None) -> float:
    cost = 0.0
    segs = list(zip(pts, pts[1:], strict=False))
    for i, (a, b) in enumerate(segs):
        for bx in boxes.values():
            r = bx.rect(PAD if bx.id not in (s.id, t.id) else 0)
            if bx.id == s.id and i == 0:
                continue
            if bx.id == t.id and i == len(segs) - 1:
                continue
            if _seg_hits_rect(a, b, r):
                cost += 100000
    for other, oends in placed:
        # arrows that merge into the same side of a box, or leave by the same side, may share
        # their last or first run
        shared = ends is not None and (oends[1] == ends[1] or oends[0] == ends[0])
        for a, b in segs:
            for c, d in zip(other, other[1:], strict=False):
                if shared:
                    if _crosses(a, b, c, d):
                        cost += 60
                    continue
                ov = _overlap(a, b, c, d)
                cost += ov * 40
                if _crosses(a, b, c, d):
                    cost += 60
    cost += sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in segs)
    cost += (len(pts) - 2) * 45
    return cost


def _covers(r, bx: Box) -> bool:
    """Whether a label's rectangle touches a box. A decision is a diamond, so the corners of
    its bounding rectangle are free."""
    q = bx.rect(1)
    if not (r[0] < q[2] and r[2] > q[0] and r[1] < q[3] and r[3] > q[1]):
        return False
    if bx.kind != "decision":
        return True
    dx = 0 if r[0] <= bx.cx <= r[2] else min(abs(r[0] - bx.cx), abs(r[2] - bx.cx))
    dy = 0 if r[1] <= bx.cy <= r[3] else min(abs(r[1] - bx.cy), abs(r[3] - bx.cy))
    return dx / (bx.w / 2 + 1) + dy / (bx.h / 2 + 1) < 1


def _label_spot(pts, text: str, boxes, taken, bounds):
    """Where a branch label reads best: beside the arrow near where it leaves its decision,
    clear of every box and every other label."""
    w = 8 + 5.0 * len(text)
    spots = []
    for a, b in zip(pts, pts[1:], strict=False):
        n = abs(a[0] - b[0]) + abs(a[1] - b[1])
        if n < w * 0.6 and abs(a[1] - b[1]) < 0.01:
            continue
        mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        if abs(a[1] - b[1]) < 0.01:
            for f in (0.5, 0.25, 0.75):
                x = a[0] + (b[0] - a[0]) * f
                spots += [(x, my - 9), (x, my + 9)]
        else:
            near = (a[0], a[1] + (14 if b[1] > a[1] else -14) + (6 if b[1] > a[1] else -6))
            spots += [(near[0] + 6 + w / 2, near[1]), (near[0] - 6 - w / 2, near[1])]
            spots += [(mx + 6 + w / 2, my), (mx - 6 - w / 2, my)]
    # in the free corner above or below a decision's point, where the arrow leaves it sideways
    (a, b) = pts[0], pts[1]
    if abs(a[1] - b[1]) < 0.01:
        back = -1 if b[0] > a[0] else 1
        spots += [(a[0] + back * (w / 2 + 2), a[1] - 23), (a[0] + back * (w / 2 + 2), a[1] + 23)]
    # last, on the line itself (its white ground breaks the line), for an arrow in a gutter
    for a, b in zip(pts, pts[1:], strict=False):
        if abs(a[0] - b[0]) < 0.01 and abs(a[1] - b[1]) > 30:
            spots += [(a[0], a[1] + (b[1] - a[1]) * f) for f in (0.5, 0.3, 0.7)]

    def clear(x, y):
        r = (x - w / 2, y - 7, x + w / 2, y + 7)
        if r[0] < bounds[0] or r[1] < bounds[1] or r[2] > bounds[2] or r[3] > bounds[3]:
            return False
        if any(_covers(r, bx) for bx in boxes.values()):
            return False
        return not any(r[0] < t[2] and r[2] > t[0] and r[1] < t[3] and r[3] > t[1] for t in taken)

    for x, y in spots:
        if clear(x, y):
            taken.append((x - w / 2, y - 7, x + w / 2, y + 7))
            return (x, y, w)
    x, y = spots[0] if spots else ((pts[0][0] + pts[1][0]) / 2, (pts[0][1] + pts[1][1]) / 2 - 9)
    return (x, y, w)


def lay_out(flow, down: bool = False) -> Layout:
    """Lanes across and steps left to right; or, with `down`, lanes as columns and steps
    running down the page."""
    lanes = tuple(flow.lanes)
    li = {k: i for i, k in enumerate(lanes)}
    boxes: dict[str, Box] = {}
    placed_at = []
    col = -1
    for s in flow.steps:
        col = s.col if s.col is not None else col + 1
        dec = (DOWN_DEC_W, DOWN_DEC_H) if down else (DEC_W, DEC_H)
        w, h = {"decision": dec, "start": (END_W, END_H), "end": (END_W, END_H)}.get(
            s.kind, (DOWN_BOX_W if down else BOX_W, BOX_H)
        )
        placed_at.append((s, col, w, h))
    ncols = max(c for _, c, _, _ in placed_at) + 1
    # down the page, each row is as tall as its tallest box and the gap below it
    tall = [
        max((h for _, c, _, h in placed_at if c == r), default=0) + ROW_GAP for r in range(ncols)
    ]
    top = [HEAD_H + sum(tall[:r]) for r in range(ncols + 1)]
    for s, col, w, h in placed_at:
        if down:
            cx = GUTTER + li[s.lane] * LANE_W + LANE_W / 2
            cy = top[col] + tall[col] / 2
        else:
            cx, cy = LABEL_W + col * COL_W + COL_W / 2, li[s.lane] * LANE_H + LANE_H / 2
        boxes[s.id] = Box(
            s.id,
            s.kind,
            li[s.lane],
            col,
            cx,
            cy,
            w,
            h,
            s.text,
            s.num,
        )
    n = len(lanes)
    if down:
        W = n * LANE_W + 2 * GUTTER
        out = Layout(lanes, boxes, width=W, height=top[ncols] + 12, down=True)
        ys = top + [top[c] + tall[c] / 2 for c in range(ncols)]
        xs = [GUTTER / 2, W - GUTTER / 2] + [GUTTER + i * LANE_W for i in range(n + 1)]
        xs += [GUTTER + i * LANE_W + LANE_W / 2 for i in range(n)]
    else:
        out = Layout(lanes, boxes, width=LABEL_W + ncols * COL_W + 24, height=n * LANE_H)
        xs = [LABEL_W + c * COL_W for c in range(ncols + 1)]
        xs += [LABEL_W + c * COL_W + COL_W / 2 for c in range(ncols)]
        ys = [i * LANE_H + 6 for i in range(n)] + [n * LANE_H - 6]
        ys += [i * LANE_H + LANE_H / 2 for i in range(n)]
        ys += [i * LANE_H + 14 for i in range(n)]
    # a decision reads in from the side the flow comes from and out the other way
    enter = {"t": 0, "l": 60, "r": 300, "b": 400} if down else {"l": 0, "t": 60, "b": 300, "r": 400}
    leave = {"b": 0, "r": 0, "l": 120, "t": 160} if down else {"r": 0, "b": 0, "t": 120, "l": 160}
    placed: list[list] = []
    used: set = set()
    labels: list = []

    # the shortest arrows are routed first, so they keep the natural sides and the long ones
    # find their way around them
    def span(e):
        a, b = boxes[e.source], boxes[e.target]
        return abs(a.cx - b.cx) + abs(a.cy - b.cy) + (400 if b.col < a.col else 0)

    routed: dict[int, dict] = {}
    for idx, e in sorted(enumerate(flow.arrows), key=lambda ie: span(ie[1])):
        s, t = boxes[e.source], boxes[e.target]
        best = None
        for sa, sb, pts in _candidates(s, t, xs, ys):
            c = _cost(pts, s, t, boxes, placed, used, ((s.id, sa), (t.id, sb)))
            # an arrow into a box's side another arrow already enters is fine; leaving
            # through a side another arrow leaves by is not
            if (s.id, sa, "out") in used:
                c += 400
            if (s.id, sa, "in") in used or (t.id, sb, "out") in used:
                c += 2000
            if t.kind == "decision":
                c += enter[sb]
            if s.kind == "decision":
                c += leave[sa]
            if best is None or c < best[0]:
                best = (c, sa, sb, pts)
        _, sa, sb, pts = best
        used |= {(s.id, sa, "out"), (t.id, sb, "in")}
        placed.append((pts, ((s.id, sa), (t.id, sb))))
        routed[idx] = {"points": pts, "label": e.label, "label_at": None}
    bounds = (
        (0, HEAD_H + 2, out.width, out.height - 2)
        if down
        else (
            LABEL_W + 2,
            2,
            out.width - 2,
            out.height - 2,
        )
    )
    for idx in sorted(routed):
        a = routed[idx]
        if a["label"]:
            a["label_at"] = _label_spot(a["points"], a["label"], boxes, labels, bounds)
        out.arrows.append(a)
    return out


FIT = {"step": (20, 3), "decision": (14, 3), "start": (20, 2), "end": (20, 2)}


def problems(lay: Layout) -> list[str]:
    """Arrows that cross a step they do not join, labels that sit on a step, and words that
    do not fit their box."""
    found = []
    cells: dict = {}
    for bx in lay.boxes.values():
        if (bx.lane, bx.col) in cells:
            found.append(f"{bx.id} sits on {cells[(bx.lane, bx.col)]}")
        cells[(bx.lane, bx.col)] = bx.id
        width, most = FIT[bx.kind]
        if len(_lines(bx.text, width)) > most:
            found.append(f"{bx.id}: {bx.text!r} runs past {most} lines")
    for lane in lay.lanes:
        if len(_lines(lane, 22 if lay.down else 17)) > (2 if lay.down else 3):
            found.append(f"lane {lane!r} runs past its lines")
    for n, a in enumerate(lay.arrows):
        pts = a["points"]
        segs = list(zip(pts, pts[1:], strict=False))
        for i, (p, q) in enumerate(segs):
            for bx in lay.boxes.values():
                r = bx.rect(1)
                if i == 0 and r[0] <= p[0] <= r[2] and r[1] <= p[1] <= r[3]:
                    continue  # the arrow leaving its own box
                if i == len(segs) - 1 and r[0] <= q[0] <= r[2] and r[1] <= q[1] <= r[3]:
                    continue  # the arrow entering its own box
                if _seg_hits_rect(p, q, bx.rect(2)):
                    found.append(f"arrow {n + 1} crosses {bx.id}")
        if a["label_at"]:
            x, y, w = a["label_at"]
            lr = (x - w / 2, y - 7, x + w / 2, y + 7)
            for bx in lay.boxes.values():
                if _covers(lr, bx):
                    found.append(f"label {a['label']!r} sits on {bx.id}")
    return found


# Drawing -------------------------------------------------------------------------------

NOIR, BLUE, GRAY, LIGHT = "#1A1A1F", "#1B3A5C", "#6B6E74", "#D0D0D0"
OFS_FONT = "Palatino Linotype, Palatino, Book Antiqua, TeX Gyre Pagella, P052, serif"
PT = 96 / 72
NUM_ATTRS = f'font-family="{OFS_FONT}" font-size="{7.5 * PT:.1f}" fill="{BLUE}" font-weight="bold"'


def _lines(text: str, width: int) -> list[str]:
    out: list[str] = []
    for para in text.split("\n"):
        out += textwrap.wrap(para, width) or [""]
    return out


def _text(look, cx, cy, text, cls, width=21, size=9.0, italic=False, bold=False, color=NOIR):
    lines = _lines(text, width)
    lh = size * PT * 1.22
    y0 = cy - lh * (len(lines) - 1) / 2
    spans = "".join(
        f'<tspan x="{cx:.1f}" y="{y0 + i * lh:.1f}">{escape(t)}</tspan>'
        for i, t in enumerate(lines)
    )
    if look == "app":
        attrs = f'class="{cls}"'
    else:
        attrs = (
            f'font-family="{OFS_FONT}" font-size="{size * PT:.1f}" fill="{color}"'
            + (' font-style="italic"' if italic else "")
            + (' font-weight="bold"' if bold else "")
        )
    return f'<text text-anchor="middle" dominant-baseline="central" {attrs}>{spans}</text>'


def svg(flow, look: str = "app", title: str | None = None, down: bool = False) -> str:
    """The chart as one SVG element. `look` is "app" or "ofs"; `down` runs it down the page."""
    if look not in ("app", "ofs"):
        raise ValueError("look is app or ofs")
    lay = lay_out(flow, down)
    W, H = lay.width, lay.height
    mid = f"ah-{flow.key}-{look}"
    a = look == "app"
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W:.0f} {H:.0f}" '
        f'width="{W:.0f}" height="{H:.0f}" role="img" aria-labelledby="{mid}-t"'
        + (' class="flowchart"' if a else "")
        + ">",
        f'<title id="{mid}-t">{escape(title or flow.name)}</title>',
        f'<defs><marker id="{mid}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
        f'markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" '
        + ('class="fc-head"' if a else f'fill="{GRAY}"')
        + "/></marker></defs>",
    ]
    out.append(
        f'<rect width="{W:.0f}" height="{H:.0f}" '
        + ('class="fc-bg"' if a else 'fill="white"')
        + "/>"
    )
    rule = 'class="fc-rule"' if a else f'stroke="{LIGHT}" stroke-width="{0.5 * PT:.2f}"'
    if lay.down:
        for i, lane in enumerate(lay.lanes):
            x = GUTTER + i * LANE_W
            if i % 2 and a:
                out.append(
                    f'<rect x="{x}" y="0" width="{LANE_W}" height="{H:.0f}" class="fc-band"/>'
                )
            out.append(f'<line x1="{x + 0.5}" y1="0" x2="{x + 0.5}" y2="{H:.0f}" {rule}/>')
            out.append(
                _text(look, x + LANE_W / 2, HEAD_H / 2, lane, "fc-lane", width=22, bold=True)
            )
        x = GUTTER + len(lay.lanes) * LANE_W
        out.append(f'<line x1="{x - 0.5}" y1="0" x2="{x - 0.5}" y2="{H:.0f}" {rule}/>')
        out.append(f'<line x1="0" y1="{HEAD_H}" x2="{W:.0f}" y2="{HEAD_H}" {rule}/>')
    else:
        for i, lane in enumerate(lay.lanes):
            y = i * LANE_H
            if i % 2 and a:
                out.append(
                    f'<rect x="0" y="{y}" width="{W:.0f}" height="{LANE_H}" class="fc-band"/>'
                )
            out.append(f'<line x1="0" y1="{y + 0.5}" x2="{W:.0f}" y2="{y + 0.5}" {rule}/>')
            out.append(
                _text(look, LABEL_W / 2, y + LANE_H / 2, lane, "fc-lane", width=17, bold=True)
            )
        out.append(f'<line x1="0" y1="{H - 0.5}" x2="{W:.0f}" y2="{H - 0.5}" {rule}/>')
        out.append(f'<line x1="{LABEL_W}" y1="0" x2="{LABEL_W}" y2="{H:.0f}" {rule}/>')
    for ar in lay.arrows:
        pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in ar["points"])
        style = 'class="fc-arrow"' if a else f'stroke="{GRAY}" stroke-width="{0.75 * PT:.2f}"'
        out.append(f'<polyline points="{pts}" fill="none" {style} marker-end="url(#{mid})"/>')
    for ar in lay.arrows:
        if ar["label_at"]:
            x, y, w = ar["label_at"]
            bg = 'class="fc-bg"' if a else 'fill="white"'
            out.append(
                f'<rect x="{x - w / 2:.1f}" y="{y - 7:.1f}" width="{w:.1f}" height="14" {bg}/>'
            )
            out.append(
                _text(
                    look, x, y, ar["label"], "fc-branch", width=40, size=8, italic=True, color=GRAY
                )
            )
    for b in lay.boxes.values():
        if b.kind == "decision":
            top, bottom = b.cy - b.h / 2, b.cy + b.h / 2
            pts = f"{b.cx},{top} {b.cx + b.w / 2},{b.cy} {b.cx},{bottom} {b.cx - b.w / 2},{b.cy}"
            st = (
                'class="fc-decision"'
                if a
                else f'fill="white" stroke="{BLUE}" stroke-width="{1 * PT:.2f}"'
            )
            out.append(f'<polygon points="{pts}" {st}/>')
            if b.num:
                nattrs = 'class="fc-num"' if a else NUM_ATTRS
                out.append(
                    f'<text x="{b.cx - b.w / 2 + 6:.1f}" y="{b.cy - b.h / 2 + 12:.1f}" {nattrs}>'
                    f"{escape(b.num)}</text>"
                )
            out.append(_text(look, b.cx, b.cy, b.text, "fc-text", width=FIT["decision"][0]))
            continue
        ends = b.kind in ("start", "end")
        rx = b.h / 2 if ends else 3
        st = (
            f'class="{"fc-end" if ends else "fc-step"}"'
            if a
            else f'fill="white" stroke="{GRAY if ends else BLUE}" stroke-width="{0.75 * PT:.2f}"'
        )
        out.append(
            f'<rect x="{b.cx - b.w / 2:.1f}" y="{b.cy - b.h / 2:.1f}" width="{b.w}" height="{b.h}" '
            f'rx="{rx}" {st}/>'
        )
        if b.num:
            nattrs = 'class="fc-num"' if a else NUM_ATTRS
            out.append(
                f'<text x="{b.cx - b.w / 2 + 6:.1f}" y="{b.cy - b.h / 2 + 12:.1f}" {nattrs}>'
                f"{escape(b.num)}</text>"
            )
        out.append(_text(look, b.cx, b.cy + (3 if b.num else 0), b.text, "fc-text", width=20))
    out.append("</svg>")
    return "\n".join(out)
