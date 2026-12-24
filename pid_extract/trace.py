"""Follow the pipes: work out which line a valve sits on, what an instrument taps and where each line runs
from and to, from the strokes of a vector PDF.

The strokes become a graph. A pipe carries on through the symbols that interrupt it, around corners and
straight through a branch point; it ends at a nozzle, an off-page connector, a relief valve or another line.
Lines that merely cross are not joined unless there is a dot. A line number is attached to the pipe it is
written along and spread from there. Where the drawing leaves room for doubt (two numbers on one run, no number
at all) nothing is filled in and the reason is recorded, because a wrong connection is worse than a blank.

Sizes are relative to the instrument bubbles of the sheet, so no measurement belongs to one drawing. Without
vector strokes (a scan) nothing is traced and the model's own reading is kept."""
from __future__ import annotations

import math
import statistics
from collections import defaultdict
from dataclasses import dataclass, field, replace

from .geometry import Box, area, center, contains_point
from .lists import nozzle_owner
from .merge import Item, Table, norm_tag

Point = tuple[float, float]
Seg = tuple[float, float, float, float]


@dataclass
class Strokes:
    segs: list[Seg] = field(default_factory=list)       # strokes that may be pipes
    shapes: list[list[Seg]] = field(default_factory=list)  # small closed outlines: reducers, boxes
    curves: list[Seg] = field(default_factory=list)     # circles and vessel heads, never pipes
    arrows: list[tuple[Point, Point]] = field(default_factory=list)   # (middle, unit direction)
    dots: list[tuple[Point, float]] = field(default_factory=list)     # (centre, radius)


# ---------- reading the page ----------
def read_strokes(page) -> Strokes:
    """page is a pdfplumber page."""
    out = Strokes()
    for o in [*page.lines, *page.curves]:
        if o.get("stroke") and not _dashed(o):
            for segs, closed in _subpaths(o):
                if _curved(segs):
                    out.curves += segs
                elif closed and 3 <= len(segs) <= 6:
                    out.shapes.append(segs)
                else:
                    out.segs += segs
        if o.get("fill") and not o.get("stroke"):
            pts = [p for i, p in enumerate(o["pts"]) if i == 0 or math.dist(p, o["pts"][i - 1]) > 0.05]
            if len(pts) > 3 and math.dist(pts[0], pts[-1]) < 0.05:
                pts.pop()
            w, h = o["x1"] - o["x0"], o["bottom"] - o["top"]
            if len(pts) == 3 and 3 < max(w, h) < 40:
                out.arrows.append(_arrow(pts))
            elif 1.5 < w < 14 and abs(w - h) < 0.1 * w and _round(o, w / 2):
                out.dots.append((((o["x0"] + o["x1"]) / 2, (o["top"] + o["bottom"]) / 2), w / 2))
    _open_arrows(out)
    for r in page.rects:  # some exports draw a line as a very thin filled box
        w, h = r["width"], r["height"]
        if r.get("fill") and min(w, h) < 3 and max(w, h) > 10:
            x, y = (r["x0"] + r["x1"]) / 2, (r["top"] + r["bottom"]) / 2
            out.segs.append((r["x0"], y, r["x1"], y) if w > h else (x, r["top"], x, r["bottom"]))
    return out


def _open_arrows(out: Strokes) -> None:
    """Flow arrows drawn as two barbs from a tip on the pipe. The barbs are taken out of the pipe strokes."""
    ends: dict[tuple, list[tuple[int, Point, Point]]] = defaultdict(list)
    for i, s in enumerate(out.segs):
        for p, q in ((s[:2], s[2:]), (s[2:], s[:2])):
            ends[round(p[0]), round(p[1])].append((i, p, q))
    barbs: set[int] = set()
    for group in ends.values():
        slant = [(i, p, q) for i, p, q in group if 3 < math.dist(p, q) < 25 and min(abs(p[0] - q[0]), abs(p[1] - q[1])) > 1.5]
        if len(slant) != 2 or any(len(ends[round(q[0]), round(q[1])]) > 1 for _, _, q in slant):
            continue
        (i, tip, a), (j, _, b) = slant
        if abs(math.dist(tip, a) - math.dist(tip, b)) > 0.15 * math.dist(tip, a):
            continue
        back = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        n = math.dist(tip, back)
        if n > 1 and min(abs(tip[0] - back[0]), abs(tip[1] - back[1])) < 0.1 * n:
            out.arrows.append((((tip[0] + back[0]) / 2, (tip[1] + back[1]) / 2), ((tip[0] - back[0]) / n, (tip[1] - back[1]) / n)))
            barbs |= {i, j}
    out.segs = [s for i, s in enumerate(out.segs) if i not in barbs]


def _subpaths(o) -> list[tuple[list[Seg], bool]]:
    out, segs, last, start = [], [], None, None

    def close() -> None:
        if segs:
            out.append((list(segs), math.dist(segs[0][:2], segs[-1][2:]) < 0.3))
            segs.clear()
    for op, *pts in o.get("path") or []:
        if op == "m":
            close()
            last = start = pts[0]
        elif op == "l" and last:
            if math.dist(last, pts[0]) > 0.3:
                segs.append((*last, *pts[0]))
            last = pts[0]
        elif op == "h" and last and start:
            if math.dist(last, start) > 0.3:
                segs.append((*last, *start))
            last = start
        elif pts:
            last = pts[-1]
    close()
    return out


def _curved(segs: list[Seg]) -> bool:
    """A curve drawn as many short straight pieces."""
    turns = [abs(math.degrees(math.asin(max(-1, min(1, _cross(_direction(a), _direction(b))))))) for a, b in zip(segs, segs[1:])]
    return len(turns) >= 5 and sum(1 < t < 35 for t in turns) > 0.7 * len(turns)


def _cross(a: Point, b: Point) -> float:
    return a[0] * b[1] - a[1] * b[0]


def _round(o, radius: float) -> bool:
    """A filled circle, whether drawn with curves or with many short sides."""
    path = o.get("path") or []
    c = ((o["x0"] + o["x1"]) / 2, (o["top"] + o["bottom"]) / 2)
    ends = [p[-1] for op, *p in path if p]
    return (sum(op == "m" for op, *_ in path) == 1 and (len(ends) >= 9 or any(op in "cvy" for op, *_ in path))
            and all(abs(math.dist(c, p) - radius) < 0.15 * radius for p in ends))


def _dashed(o) -> bool:
    d = o.get("dash")
    return bool(d and d[0])


def _arrow(p: list[Point]) -> tuple[Point, Point]:
    """The tip of a flow arrow is the corner opposite the side that is nearest to square with the axis."""
    best = max(range(3), key=lambda i: _tipness(p[i], p[(i + 1) % 3], p[(i + 2) % 3]))
    tip, a, b = p[best], p[(best + 1) % 3], p[(best + 2) % 3]
    base = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    n = math.dist(tip, base) or 1
    return ((tip[0] + base[0]) / 2, (tip[1] + base[1]) / 2), ((tip[0] - base[0]) / n, (tip[1] - base[1]) / n)


def _tipness(t: Point, a: Point, b: Point) -> float:
    la, lb, base = math.dist(t, a), math.dist(t, b), math.dist(a, b)
    return -abs(la - lb) / max(la, lb, 1e-6) + 0.1 * min(la, lb) / max(base, 1e-6)


def _length(s: Seg) -> float:
    return math.hypot(s[2] - s[0], s[3] - s[1])


def _direction(s: Seg) -> Point:
    n = _length(s) or 1
    return ((s[2] - s[0]) / n, (s[3] - s[1]) / n)


def _parallel(a: Point, b: Point, tol: float = 0.1) -> bool:
    return abs(a[0] * b[1] - a[1] * b[0]) < tol


def _along(p: Point, s: Seg) -> tuple[float, float]:
    """(distance along s from its start, distance off its axis)"""
    d = _direction(s)
    vx, vy = p[0] - s[0], p[1] - s[1]
    return vx * d[0] + vy * d[1], abs(vx * d[1] - vy * d[0])


def _grow(b: Box, by: float) -> Box:
    return (b[0] - by, b[1] - by, b[2] + by, b[3] + by)


def _within(s: Seg, b: Box) -> bool:
    return contains_point(b, s[0], s[1]) and contains_point(b, s[2], s[3])


def _on_edge(s: Seg, b: Box) -> bool:
    """Running along the very edge of a box: perhaps a pipe passing by the symbol and not part of it."""
    in_ = _grow(b, -0.05 * min(b[2] - b[0], b[3] - b[1]))
    return max(s[0], s[2]) < in_[0] or min(s[0], s[2]) > in_[2] or max(s[1], s[3]) < in_[1] or min(s[1], s[3]) > in_[3]


def _covered(s: Seg, areas: list[Box]) -> bool:
    """Every part of the stroke lies in one area or another (a long pipe crosses several)."""
    steps = max(1, math.ceil(_length(s) / 20))
    return all(any(contains_point(_grow(a, 0.5), s[0] + (s[2] - s[0]) * i / steps, s[1] + (s[3] - s[1]) * i / steps)
                   for a in areas) for i in range(steps + 1))


def _drop_dashes(segs: list[Seg], unit: float) -> list[Seg]:
    """Signal lines are often drawn dash by dash: three or more short strokes in a row with small gaps."""
    rows: dict[tuple, list[int]] = defaultdict(list)
    for i, s in enumerate(segs):
        if _length(s) > 0.6 * unit:
            continue
        if abs(s[1] - s[3]) < 0.2:
            rows["h", round(s[1] * 2)].append(i)
        elif abs(s[0] - s[2]) < 0.2:
            rows["v", round(s[0] * 2)].append(i)
    gone: set[int] = set()
    for (way, _), idx in rows.items():
        k = 0 if way == "h" else 1
        ends = sorted((min(segs[i][k], segs[i][k + 2]), max(segs[i][k], segs[i][k + 2]), i) for i in idx)
        run = [ends[0]]
        for e in [*ends[1:], (float("inf"), float("inf"), -1)]:
            if 0.8 < e[0] - run[-1][1] < 0.3 * unit:
                run.append(e)
                continue
            if len(run) >= 3:
                gone.update(i for *_, i in run)
            run = [e]
    return [s for i, s in enumerate(segs) if i not in gone]


# ---------- the graph ----------
@dataclass
class Edge:
    a: int
    b: int
    seg: Seg | None              # None for a jump across a symbol
    labels: dict[str, float] = field(default_factory=dict)  # line number -> distance from its label


class Network:
    def __init__(self, strokes: Strokes, items: list[Item], tables: list[Table], width: float, height: float):
        bubbles = [i.fields["bubble_size"] for i in items if i.fields.get("bubble_size")] or \
                  [min(i.box[2] - i.box[0], i.box[3] - i.box[1]) for i in items if i.kind == "instrument"]
        self.unit = unit = statistics.median(bubbles) if len(bubbles) >= 3 else min(width, height) * 0.022
        self.arrows = strokes.arrows
        self.items = items
        self.valves = [i for i in items if i.kind == "valve"]
        self.spots: dict[int, Item] = {}   # node -> the symbol it stands for
        self.points: list[Point] = []
        self.edges: list[Edge] = []
        self.at: dict[int, list[int]] = defaultdict(list)

        bubbles_ = [i.box for i in items if i.kind == "instrument" and not self._is_valve(i)]
        solid = bubbles_ + [i.box for i in items if i.kind == "off_page"] + [t.box for t in tables]
        equipment = [i.box for i in items if i.kind == "equipment"]
        segs = []
        open_ = [s for shape in strokes.shapes for s in shape
                 if max(max(q[0], q[2]) for q in shape) - min(min(q[0], q[2]) for q in shape) > unit
                 or max(max(q[1], q[3]) for q in shape) - min(min(q[1], q[3]) for q in shape) > unit]
        for s in _drop_dashes(strokes.segs + open_, unit):
            if any(_within(s, _grow(b, 1.5)) for b in solid) or any(_within(s, _grow(b, 0.06 * unit)) for b in equipment):
                continue
            if any(_within(s, _grow(v.box, 0.08 * unit)) and _length(s) < 1.2 * unit and not (_on_edge(s, v.box) and any(
                    o is not v and _along(center(o.box), s)[1] < 0.07 * unit and _gap(o.box, s[:2]) < 1.5 * unit for o in self.valves))
                   for v in self.valves):
                continue
            if _length(s) > 0.9 * (width if abs(s[0] - s[2]) > abs(s[1] - s[3]) else height):  # sheet border
                continue
            segs.append(s)
        segs = self._drop_ticks(_join_overlaps(segs), [s for shape in strokes.shapes for s in shape])
        self._build(segs, [d for d in strokes.dots if d[1] < 0.15 * unit])
        self._cross_symbols()
        self._cross_gaps(strokes)

    @staticmethod
    def _is_valve(i: Item) -> bool:
        return "valve" in (i.fields.get("symbol") or "").lower()

    def _drop_ticks(self, segs: list[Seg], outlines: list[Seg]) -> list[Seg]:
        """Flange faces and spec breaks: short strokes with free ends, set square across a pipe."""
        def tick(i: int, s: Seg) -> bool:
            n = _length(s)
            if n > 0.8 * self.unit:
                return False
            crossed = False
            for j, o in enumerate(segs + outlines):
                if i == j or _parallel(_direction(s), _direction(o), 0.5):
                    continue
                for p in ((s[0], s[1]), (s[2], s[3])):  # an end that touches something is not free
                    t, off = _along(p, o)
                    if off < 0.6 and -0.6 <= t <= _length(o) + 0.6:
                        return False
                if j >= len(segs):
                    continue
                x = _crossing(s, o, 0.12 * self.unit)
                if x and abs(_along(x, s)[0] - n / 2) < 0.2 * n:
                    crossed = True
            return crossed
        return [s for i, s in enumerate(segs) if not tick(i, s)]

    def _node(self, p: Point, tol: float = 1.2) -> int:
        for i, q in enumerate(self.points):
            if abs(p[0] - q[0]) <= tol and abs(p[1] - q[1]) <= tol:
                return i
        self.points.append(p)
        return len(self.points) - 1

    def _connect(self, a: int, b: int, seg: Seg | None) -> None:
        if a == b or any({self.edges[e].a, self.edges[e].b} == {a, b} for e in self.at[a]):
            return
        self.edges.append(Edge(a, b, seg))
        for n in (a, b):
            self.at[n].append(len(self.edges) - 1)

    def _build(self, segs: list[Seg], dots: list[tuple[Point, float]]) -> None:
        ends = [(s[0], s[1]) for s in segs] + [(s[2], s[3]) for s in segs]
        joints: list[tuple[Point, float]] = []
        for c, r in dots:  # a dot joins whatever reaches it
            reach = r + 0.1 * self.unit
            hits = sum(-reach <= _along(c, s)[0] <= _length(s) + reach and _along(c, s)[1] < 0.8 for s in segs)
            if hits >= 2:
                joints.append((c, reach))
        for c, _ in joints:
            self.points.append(c)
        for s in segs:
            n, cuts = _length(s), []
            for p, reach in [(q, 0.8) for q in ends] + joints:
                t, off = _along(p, s)
                if off < 0.8 and -reach <= t <= n + reach:
                    cuts.append((t, p))
            cuts += [(0.0, (s[0], s[1])), (n, (s[2], s[3]))]
            nodes: list[int] = []
            for t, p in sorted(cuts):
                near = next((i for i, (c, reach) in enumerate(joints) if math.dist(c, p) <= reach), None)
                k = near if near is not None else self._node(p)
                if not nodes or nodes[-1] != k:
                    nodes.append(k)
            for a, b in zip(nodes, nodes[1:]):
                self._connect(a, b, (*self.points[a], *self.points[b]))

    def name(self, i: Item) -> str:
        """A nozzle mark that several vessels use needs the vessel's tag to mean anything."""
        shared = i.kind == "nozzle" and len({nozzle_owner(o, self.items) for o in self.items
                                             if o.kind == "nozzle" and norm_tag(o.tag) == norm_tag(i.tag)}) > 1
        owner = nozzle_owner(i, self.items) if shared else None
        return _name(i, owner) + (" (equipment not clear)" if shared and not owner else "")

    def loose(self) -> list[int]:
        return [n for n, es in self.at.items() if len(es) == 1]

    def _cross_symbols(self) -> None:
        for v in self.valves + [i for i in self.items if i.kind == "instrument" and self._is_valve(i)]:
            zone, (cx, cy) = _grow(v.box, 0.12 * self.unit), center(v.box)
            ends = [n for n in self.loose() if n not in self.spots
                    and (contains_point(zone, *self.points[n]) or self._aims_at(n, v.box))]
            for e in self.edges:  # both ends of a stub: only the nearer one meets the symbol
                if e.a in ends and e.b in ends:
                    ends.remove(max(e.a, e.b, key=lambda n: math.dist(self.points[n], (cx, cy))))
            through = None
            if not ends:
                for k, e in enumerate(self.edges):
                    if e.seg and _along((cx, cy), e.seg)[1] < 0.15 * min(v.box[2] - v.box[0], v.box[3] - v.box[1]) \
                            and 0 < _along((cx, cy), e.seg)[0] < _length(e.seg):
                        through = k
                        break
            self.points.append((cx, cy))
            hub = len(self.points) - 1
            self.spots[hub] = v
            if through is not None:  # the pipe is drawn through the symbol: cut it there
                e = self.edges[through]
                a, b = e.a, e.b
                self.at[a].remove(through)
                self.at[b].remove(through)
                e.a = e.b = -1
                e.seg = None
                self._connect(a, hub, (*self.points[a], cx, cy))
                self._connect(hub, b, (cx, cy, *self.points[b]))
            for n in ends:
                self._connect(hub, n, None)

    def _aims_at(self, n: int, b: Box) -> bool:
        """A pipe that stops just short of a symbol (at a flange, say) and points at the middle of it."""
        way, p, c = self._outward(n), self.points[n], center(b)
        if way is None or _gap(b, p) > 0.5 * self.unit:
            return False
        v = (c[0] - p[0], c[1] - p[1])
        return way[0] * v[0] + way[1] * v[1] > 0 and abs(_cross(way, v)) < 0.07 * self.unit

    def _cross_gaps(self, strokes: Strokes) -> None:
        """Reducers, flanges, orifices: two loose ends that face each other with something drawn in between."""
        ends = [n for n in self.loose() if n not in self.spots]
        drawn = strokes.segs + strokes.curves + [s for shape in strokes.shapes for s in shape]
        pairs = []
        for i, a in enumerate(ends):
            for b in ends[i + 1:]:
                gap = math.dist(self.points[a], self.points[b])
                if gap > 0.8 * self.unit:
                    continue
                da, db = self._outward(a), self._outward(b)
                if not da or not db:
                    continue
                way = _direction((*self.points[a], *self.points[b]))
                if da[0] * way[0] + da[1] * way[1] < 0.99 or db[0] * way[0] + db[1] * way[1] > -0.99:
                    continue
                pa, pb = self.points[a], self.points[b]
                room = _grow((min(pa[0], pb[0]), min(pa[1], pb[1]), max(pa[0], pb[0]), max(pa[1], pb[1])), 0.3 * self.unit)
                broken = any(_crossing((*pa, *pb), e.seg, 0) for e in self.edges if e.seg and not {e.a, e.b} & {a, b}
                             and _length(e.seg) > self.unit)  # drawn with a gap where another line crosses
                if gap < 0.1 * self.unit or broken or any(_within(s, room) for s in drawn):
                    pairs.append((gap, a, b))
        used: set[int] = set()
        for _, a, b in sorted(pairs):
            if a not in used and b not in used:
                used |= {a, b}
                self._connect(a, b, None)

    def _outward(self, n: int) -> Point | None:
        e = self.edges[self.at[n][0]]
        if not e.seg:
            return None
        o = e.b if e.a == n else e.a
        return _direction((*self.points[o], *self.points[n]))

    # ---------- walking ----------
    def heading(self, k: int, n: int) -> Point:
        """Direction of travel when edge k arrives at node n."""
        e = self.edges[k]
        o = e.b if e.a == n else e.a
        return _direction((*self.points[o], *self.points[n]))

    def onward(self, k: int, n: int) -> int | None:
        """The edge the same pipe continues on after arriving at node n along edge k."""
        others = [o for o in self.at[n] if o != k]
        v = self.spots.get(n)
        if v is not None and _is_relief(v):
            return None
        if len(others) == 1:
            return others[0]
        if v is not None:
            return self._through(k, n, others)
        way = self.heading(k, n)
        ahead = [o for o in others if sum(p * q for p, q in zip(way, self.heading(o, n))) < -0.97]
        return ahead[0] if len(ahead) == 1 else None


    def _through(self, k: int, hub: int, others: list[int]) -> int | None:
        """The pipe on the far side of a valve that also has leads to its actuator or switches."""
        e = self.edges[k]
        start = e.b if e.a == hub else e.a
        behind = [o for o in self.at[start] if o != k and self.edges[o].seg]
        way = _direction(e.seg) if e.seg else self.heading(behind[0], start) if len(behind) == 1 else None
        if way is None:
            return None
        ahead = []
        for o in others:
            f = self.edges[o]
            p, q = self.points[f.b if f.a == hub else f.a], self.points[start]
            v = (p[0] - q[0], p[1] - q[1])
            if abs(_cross(way, v)) < 0.05 * self.unit and math.hypot(*v) > 1.5 * math.dist(q, self.points[hub]):
                ahead.append(o)
        return ahead[0] if len(ahead) == 1 else None


def _is_relief(v: Item) -> bool:
    text = f"{v.fields.get('valve_type') or ''} {v.fields.get('symbol') or ''}".lower()
    return "relief" in text or "safety" in text or (v.tag or "").split("-")[0] in ("PSV", "PRV", "TSV", "RV", "SV")


def _crossing(a: Seg, b: Seg, slack: float) -> Point | None:
    da, db = _direction(a), _direction(b)
    det = da[0] * db[1] - da[1] * db[0]
    if abs(det) < 1e-6:
        return None
    vx, vy = b[0] - a[0], b[1] - a[1]
    t, u = (vx * db[1] - vy * db[0]) / det, (vx * da[1] - vy * da[0]) / det
    if -0.5 <= t <= _length(a) + 0.5 and -slack <= u <= _length(b) + slack:
        return a[0] + da[0] * t, a[1] + da[1] * t
    return None


def _join_overlaps(segs: list[Seg]) -> list[Seg]:
    """Strokes drawn twice, or in touching pieces, become one."""
    rows, out = defaultdict(list), []
    for s in segs:
        if abs(s[1] - s[3]) < 0.2:
            rows["h", round(s[1])].append((min(s[0], s[2]), max(s[0], s[2]), s[1]))
        elif abs(s[0] - s[2]) < 0.2:
            rows["v", round(s[0])].append((min(s[1], s[3]), max(s[1], s[3]), s[0]))
        else:
            out.append(s)
    for (way, _), runs in rows.items():
        runs.sort()
        cur = list(runs[0])
        for lo, hi, at in [*runs[1:], (float("inf"),) * 3]:
            if lo <= cur[1] + 0.3 and abs(at - cur[2]) < 0.3:
                cur[1] = max(cur[1], hi)
                continue
            out.append((cur[0], cur[2], cur[1], cur[2]) if way == "h" else (cur[2], cur[0], cur[2], cur[1]))
            cur = [lo, hi, at]
    return out


# ---------- line numbers ----------
def _attach_labels(net: Network, labels: list[Item]) -> list[tuple[Item, int]]:
    """Put each line number on the pipe it is written along. Labels on one sheet keep to one side of their
    pipe, so the clear cases teach which side to prefer in the crowded ones."""
    options = []
    for lab in labels:
        b = lab.box
        flat = b[2] - b[0] >= b[3] - b[1]
        tall = (b[3] - b[1]) if flat else (b[2] - b[0])
        lo, hi = (b[0], b[2]) if flat else (b[1], b[3])
        found: dict[float, tuple[float, int]] = {}
        for k, e in enumerate(net.edges):
            if not e.seg or (abs(e.seg[1] - e.seg[3]) if flat else abs(e.seg[0] - e.seg[2])) > 1:
                continue
            i = 0 if flat else 1
            s0, s1 = sorted((e.seg[i], e.seg[i + 2]))
            shared = min(hi, s1) - max(lo, s0)
            side = (e.seg[1 - i] - (b[1 - i] + b[3 - i]) / 2) / max(tall, 1)
            if shared > 0.25 * (hi - lo) and abs(side) < 3:
                key = round(side, 1)
                if key not in found or shared > found[key][0]:
                    found[key] = (shared, k)
        options.append((lab, flat, sorted((abs(s), s, k) for s, (_, k) in found.items())))
    usual = {}
    for flat in (True, False):
        sides = [o[0][1] > 0 for _, f, o in options if f == flat and len(o) == 1]
        usual[flat] = statistics.mode(sides) if len(sides) >= 3 and max(sides.count(True), sides.count(False)) >= 0.7 * len(sides) else None
    placed = []
    for lab, flat, o in options:
        if len(o) > 1 and usual[flat] is not None:
            o = [x for x in o if (x[1] > 0) == usual[flat]] or o
        if o and (len(o) == 1 or o[0][0] < 0.7 * o[1][0]):
            placed.append((lab, o[0][2]))
        else:
            lab.flags.append("pipe not found for this label" if not o else "could belong to either of two pipes")
    return placed


def _spread(net: Network, placed: list[tuple[Item, int]]) -> None:
    home: dict[int, set[str]] = defaultdict(set)
    for lab, k in placed:
        home[k].add(lab.tag)
    for lab, k in placed:
        for n in (net.edges[k].a, net.edges[k].b):
            net.edges[k].labels.setdefault(lab.tag, 0)
            cur, node, far, seen = k, n, 0.0, {k}
            while (nxt := net.onward(cur, node)) is not None and nxt not in seen:
                if home[nxt] - {lab.tag}:
                    break  # another number starts here
                seen.add(nxt)
                e = net.edges[nxt]
                node = e.b if e.a == node else e.a
                far += _length(e.seg) if e.seg else 0
                e.labels[lab.tag] = min(far, e.labels.get(lab.tag, float("inf")))
                cur = nxt


def _line_at(net: Network, n: int) -> tuple[str | None, str, list[int]]:
    """(line number, how sure and why, edges walked) for a symbol at node n."""
    sets = [set(net.edges[k].labels) for k in net.at[n]]
    known = [s for s in sets if s]
    if known:
        common = set.intersection(*known)
        if len(common) == 1:
            both = len(known) >= 2
            return next(iter(common)), "on the pipe" if both else "one side is on this pipe, the other has no number", []
        if len(set.union(*known)) > 1:
            return None, "between " + " and ".join(sorted(set.union(*known))), []
    # Not on a numbered pipe: is it a dead end tapping off exactly one? The numbered pipe has to run on past the
    # tap, and nothing on the branch may lead anywhere else.
    taps: dict[int, set[str]] = {}
    seen, walked, open_end, todo = {n}, [], False, [n]
    while todo:
        m = todo.pop()
        for k in net.at[m]:
            o = _other(net, k, m)
            if k not in walked:
                walked.append(k)
            if o in seen:
                continue
            seen.add(o)
            here = [net.edges[j].labels for j in net.at[o] if net.edges[j].labels]
            if here:
                names = set().union(*here)
                taps[o] = names
                if len(names) != 1 or len(here) < 2:
                    open_end = True
                continue
            v = net.spots.get(o)
            if _place(net, o) is not None or (v is not None and _is_relief(v)) or _near_miss(net, o, seen):
                open_end = True
            todo.append(o)
    names = set().union(*taps.values()) if taps else set()
    if len(taps) == 1 and not open_end:
        return next(iter(names)), "on a branch off the pipe", walked
    if len(names) > 1:
        return None, "no line number on this run; it joins " + " and ".join(sorted(names)), walked
    return None, "no line number on this pipe" + (f"; it meets {next(iter(names))}" if names else ""), walked


def _near_miss(net: Network, n: int, seen: set[int]) -> bool:
    """A loose end right beside a symbol it is not joined to: the trace is probably broken there."""
    return len(net.at[n]) == 1 and n not in net.spots and any(
        h not in seen and not any(_other(net, k, h) in seen for k in net.at[h]) and _gap(v.box, net.points[n]) < 0.5 * net.unit
        for h, v in net.spots.items())


# ---------- where a pipe ends ----------
def _place(net: Network, n: int, wall: bool = False) -> Item | None:
    """The connector or nozzle at a loose end, or (wall) where a pipe meets the outline of a vessel."""
    if (len(net.at[n]) != 1 and not wall) or n in net.spots:
        return None
    p = net.points[n]
    for i in net.items:
        if i.kind == "off_page" and contains_point(_grow(i.box, 0.25 * net.unit), *p):
            return i
    marks = sorted((_gap(i.box, p), i.id, i) for i in net.items if i.kind == "nozzle")
    if marks and marks[0][0] < 0.6 * net.unit and (len(marks) == 1 or marks[1][0] > 1.3 * marks[0][0] + 1):
        return marks[0][2]
    return None


def _gap(b: Box, p: Point) -> float:
    return math.hypot(max(b[0] - p[0], 0, p[0] - b[2]), max(b[1] - p[1], 0, p[1] - b[3]))


def _name(i: Item, owner: str | None = None) -> str:
    if i.kind == "off_page":
        return " ".join(filter(None, [i.fields.get("text_nearby"), f"({i.tag})" if i.tag else None])) or "off-page connector"
    return (f"{owner} nozzle {i.tag}" if owner else f"Nozzle {i.tag}") if i.kind == "nozzle" else i.tag or "untagged valve"


VIA = ", by an unnumbered line"  # always downstream, so only good for the "to" end


def _end(net: Network, k: int, n: int, line: str) -> tuple[str | None, list[int]]:
    """What is at the end of a line, arriving at node n along edge k."""
    place = _place(net, n, wall=len(net.at[n]) == 3 and not any(net.edges[o].labels for o in net.at[n] if o != k))
    if place:
        return net.name(place), []
    v = net.spots.get(n)
    if v is not None:  # only a relief valve ends a line; anywhere else the trace was lost at the symbol
        return (v.tag if _is_relief(v) else None), []
    if len(net.at[n]) < 3:
        return None, []
    others = {frozenset(net.edges[o].labels) for o in net.at[n] if o != k and net.edges[o].labels}
    names = set().union(*others) - {line} if others else set()
    if len(names) == 1:
        return f"Line {next(iter(names))}", []
    if names:
        return None, []
    # it joins a run without a number: say where that run leads if the arrows agree on one way
    found = []
    for o in net.at[n]:
        if o == k:
            continue
        cur, node, walked = o, _other(net, o, n), [o]
        flows = _flow(net, o, n)
        while (nxt := net.onward(cur, node)) is not None and nxt not in walked:
            flows += _flow(net, nxt, node)
            walked.append(nxt)
            node, cur = _other(net, nxt, node), nxt
        place = _place(net, node)
        if place and flows > 0:
            found.append((place, walked))
    return (f"{net.name(found[0][0])}{VIA}", found[0][1]) if len(found) == 1 else (None, [])


def _other(net: Network, k: int, n: int) -> int:
    e = net.edges[k]
    return e.b if e.a == n else e.a


def _flow(net: Network, k: int, start: int) -> int:
    """Arrows on edge k that point away from node start, minus those that point towards it."""
    e = net.edges[k]
    if not e.seg:
        return 0
    way, total = _direction((*net.points[start], *net.points[_other(net, k, start)])), 0
    for mid, d in net.arrows:
        t, off = _along(mid, e.seg)
        if off < 1.5 and 0 <= t <= _length(e.seg):
            dot = d[0] * way[0] + d[1] * way[1]
            total += 1 if dot > 0.95 else -1 if dot < -0.95 else 0
    return total


def _ends_of(net: Network, line: str, start: int) -> dict:
    """Walk both ways from the label and describe the two ends."""
    walked, ends, flows = [start], [], 0
    for n in (net.edges[start].a, net.edges[start].b):
        cur, node, sign = start, n, 1 if n == net.edges[start].b else -1
        if sign == 1:
            flows += _flow(net, start, _other(net, start, n))
        blocked = False
        while (nxt := net.onward(cur, node)) is not None and nxt not in walked:
            if set(net.edges[nxt].labels) - {line}:
                blocked = True  # the change of number happens somewhere along here
                break
            flows += sign * _flow(net, nxt, node)
            walked.append(nxt)
            node, cur = _other(net, nxt, node), nxt
        if blocked:
            rest = sorted(set(net.edges[nxt].labels) - {line})
            between = {}  # a tagged valve where the two numbers meet is the better answer
            while nxt is not None and line in net.edges[nxt].labels and len(walked) < 5000:
                v = net.spots.get(node)
                if v is not None and v.tag:
                    between[v.tag] = v
                walked.append(nxt)
                node, cur = _other(net, nxt, node), nxt
                nxt = net.onward(cur, node)
                if nxt in walked:
                    break
            v = net.spots.get(node)
            if v is not None and v.tag:
                between[v.tag] = v
            ends.append((next(iter(between)) if len(between) == 1 else f"Line {rest[0]}", []))
        else:
            ends.append(_end(net, cur, node, line))
    (a, wa), (b, wb) = ends
    if flows < 0:
        a, b = b, a
    if a and (a.endswith(VIA) or (a == b and not a.startswith("Line "))):  # from and to one line is a bypass
        a = None
    return {"from": a, "to": b, "arrows": abs(flows), "walked": walked + wa + wb}


# ---------- everything together ----------
def _path(net: Network, edges) -> list[list[float]]:
    out = []
    for k in dict.fromkeys(edges):
        e = net.edges[k]
        if e.a >= 0:
            out.append([round(v, 1) for v in (*net.points[e.a], *net.points[e.b])])
    return out


def _note(item: Item, key: str, value: str | None, confidence: float, how: str, path: list) -> None:
    read = item.fields.get(key)
    entry = {"value": value, "confidence": round(confidence, 2) if value else None, "how": how, "page": item.page, "path": path}
    item.fields.setdefault("trace", {})[key] = entry
    if value:
        if key == "line_number" and read and norm_tag(read) != norm_tag(value):
            item.flags.append(f"line number: the pipe leads to {value}, the model read {read}")
        item.fields[key] = value
    elif read:
        entry["how"] = f"read by the model; the pipe trace could not confirm it ({how})"


def trace_page(strokes: Strokes, items: list[Item], tables: list[Table], width: float, height: float,
               areas: list[Box] | None = None) -> dict:
    """Adds line numbers, connections and line ends to the items of one page. Returns a short summary.
    areas are the parts of the page that were read: a pipe is not followed where its labels are unknown."""
    if areas is not None:
        strokes = replace(strokes, segs=[s for s in strokes.segs if _covered(s, areas)])
    if len(strokes.segs) < 20:
        return {"traced": False}
    net = Network(strokes, items, tables, width, height)
    labels = [i for i in items if i.kind == "line" and i.tag and area(i.box) > 0]
    placed = _attach_labels(net, labels)
    if not placed:
        return {"traced": False}
    _spread(net, placed)

    for n, v in net.spots.items():
        line, how, walked = _line_at(net, n)
        if not net.at[n]:
            how = "no pipe found at this symbol"
        path = _path(net, [k for k, e in enumerate(net.edges) if line in e.labels] + walked if line else [])
        if how.startswith("between ") and not v.fields.get("connected_to"):
            _note(v, "connected_to", how[8:], 0.85, "a different line number on each side", [])
        _note(v, "line_number", line, {"on the pipe": 0.9, "on a branch off the pipe": 0.8}.get(how, 0.7), how, path)

    runs: dict[str, list[dict]] = defaultdict(list)
    for lab, k in placed:
        runs[lab.tag].append(_ends_of(net, lab.tag, k))
    for lab, k in placed:
        got = runs[lab.tag]
        # the same number on several labels: keep what they agree on
        for key in ("from", "to"):
            values = {r[key] for r in got if r[key] and r[key] != f"Line {lab.tag}"}
            sure = min(r["arrows"] for r in got) > 0
            value = next(iter(values)) if len(values) == 1 and sure else None
            how = ("followed the pipe and its flow arrows" if value else
                   "no flow arrow, so the direction is not known: one end is " + " / ".join(sorted(values)) if values and not sure else
                   "several ends found: " + " / ".join(sorted(values)) if len(values) > 1 else "the end of the pipe was not recognised")
            _note(lab, key, value, 0.85, how, _path(net, [w for r in got for w in r["walked"]]))

    for i in items:
        if i.kind == "off_page":
            ends = [n for n in net.loose() if contains_point(_grow(i.box, 0.25 * net.unit), *net.points[n])]
            names = {t for n in ends for t in net.edges[net.at[n][0]].labels}
            line = next(iter(names)) if len(names) == 1 else None
            how = "on the pipe" if line else "the pipe has no line number" if ends and not names else "no single pipe found"
            _note(i, "line_number", line, 0.9, how, _path(net, [k for k, e in enumerate(net.edges) if line in e.labels] if line else []))
        elif i.kind == "instrument" and not net._is_valve(i) and "square" not in (i.fields.get("symbol") or "").lower():
            _trace_instrument(net, i)
    return {"traced": True, "labels_placed": len(placed), "labels": len(labels), "arrows": len(strokes.arrows)}


def _trace_instrument(net: Network, i: Item) -> None:
    """Follow the solid lead from a field instrument to its nozzle, pipe or valve."""
    starts = [n for n in net.loose() if contains_point(_grow(i.box, 0.08 * net.unit), *net.points[n])]
    if not starts:
        return
    found: dict[str, str | None] = {}
    seen, walked, todo = set(starts), [], list(starts)
    while todo and len(walked) < 60:
        n = todo.pop()
        for k in net.at[n]:
            e = net.edges[k]
            if e.labels:
                continue
            walked.append(k)
            o = _other(net, k, n)
            if o in seen:
                continue
            seen.add(o)
            lines = set().union(*(net.edges[j].labels for j in net.at[o])) if net.at[o] else set()
            v, place = net.spots.get(o), _place(net, o)
            if v is not None and v.tag:
                found[v.tag] = None
            elif lines:
                found[f"Line {sorted(lines)[0]}" if len(lines) == 1 else "?"] = sorted(lines)[0] if len(lines) == 1 else None
            elif place is not None:
                found[net.name(place)] = None
            else:
                todo.append(o)
    if len(found) == 1 and "?" not in found:
        (name, line), = found.items()
        path = _path(net, walked)
        _note(i, "connected_to", name, 0.85, "followed the solid lead", path)
        if line and name.startswith("Line "):
            _note(i, "line_number", line, 0.85, "followed the solid lead", path)
    elif found:
        _note(i, "connected_to", None, 0, "several candidates: " + " / ".join(sorted(k for k in found if k != "?")), [])


def trace_pdf(pdf_path: str, items: list[Item], tables: list[Table], areas: dict[int, list[Box]]) -> dict[int, dict]:
    """Trace every page that was read. A page that cannot be traced keeps the model's readings."""
    import pdfplumber
    out = {}
    with pdfplumber.open(pdf_path) as pdf:
        for p, boxes in areas.items():
            page = pdf.pages[p]
            if not boxes:
                continue
            out[p] = trace_page(read_strokes(page), [i for i in items if i.page == p], [t for t in tables if t.page == p],
                                page.width, page.height, boxes)
    return out
