"""Stage 2: merge duplicate sightings from overlapping tiles, then snap instrument
boxes onto the exact vector symbol when the PDF has one."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .extract import Detection, TableDetection
from .geometry import Box, area, center, contains_point, dist, expand, intersection, iou, union
from .vector import Shape


def norm_tag(tag: str | None) -> str | None:
    if not tag:
        return None
    t = tag.upper().replace("″", '"').replace("”", '"').replace("“", '"')
    t = re.sub(r"\s*-\s*", "-", t)
    t = re.sub(r"\s+", "", t)
    return t or None


def instrument_tag(d: Detection) -> str | None:
    L, N = d.fields.get("letters"), d.fields.get("number")
    if L and N:
        return norm_tag(f"{L}-{N}")
    return norm_tag(d.tag)


def key_tag(d: Detection) -> str | None:
    return instrument_tag(d) if d.kind == "instrument" else norm_tag(d.tag)


@dataclass
class Item:
    id: str
    kind: str
    tag: str | None
    page: int
    box: Box
    confidence: float
    fields: dict
    sources: list[str]
    located_by: str = "model"
    flags: list[str] = field(default_factory=list)


def join_cut_text(a: str, b: str, min_overlap: int = 6) -> str | None:
    """Rebuild a label from two readings of it, where a tile edge cut one or both.
    Returns None when they do not fit together."""
    if len(min(a, b, key=len)) >= min_overlap and (a in b or b in a):
        return max(a, b, key=len)
    for x, y in ((a, b), (b, a)):
        for n in range(min(len(x), len(y)) - 1, min_overlap - 1, -1):
            if x[-n:] == y[:n]:
                return x + y[n:]
    return None


def _cut_label(a: Detection, b: Detection) -> bool:
    """Same text label, seen in two tiles, with at least one of them cutting it."""
    if a.kind not in ("line", "off_page") or (a.fully_visible and b.fully_visible):
        return False
    ta, tb = key_tag(a), key_tag(b)
    if not (ta and tb and intersection(a.box, b.box) > 0):
        return False
    joined = join_cut_text(ta, tb)
    whole = [t for t, d in ((ta, a), (tb, b)) if d.fully_visible]
    return joined is not None and (not whole or joined == whole[0])


def _piece_of(a: Detection, b: Detection) -> bool:
    """Is a only a piece of b, left over where a tile edge cut the symbol, label or vessel?"""
    if a.fully_visible or a.kind != b.kind or a.page != b.page or not area(a.box):
        return False
    ta, tb = key_tag(a), key_tag(b)
    if a.kind == "equipment":  # a long vessel spans tiles: pieces overlap and line up along one axis
        if b.fully_visible or not intersection(a.box, b.box) or (ta and not (tb and tb != ta and ta in tb)):
            return False
        return any(abs(a.box[i] - b.box[i]) + abs(a.box[i + 2] - b.box[i + 2]) < 0.1 * (b.box[i + 2] - b.box[i])
                   for i in (0, 1))
    inside = intersection(a.box, b.box) >= 0.7 * area(a.box) and area(a.box) < 0.8 * area(b.box)
    if a.kind == "instrument":  # bubbles do not overlap, so a cut one inside a whole one is the same bubble
        return inside and b.fully_visible
    return inside and a.kind in ("line", "off_page") and bool(ta and tb and ta in tb)


def _same(a: Detection, b: Detection) -> bool:
    if a.kind != b.kind or a.page != b.page:
        return False
    if _piece_of(a, b) or _piece_of(b, a):
        return True
    ta, tb = key_tag(a), key_tag(b)
    if ta and tb and ta != tb:
        return _cut_label(a, b)
    if (ta is None) != (tb is None):
        # one tile read the tag, the other did not: same item only if boxes clearly overlap
        return iou(a.box, b.box) > 0.4
    size = max(a.box[2] - a.box[0], a.box[3] - a.box[1], b.box[2] - b.box[0], b.box[3] - b.box[1])
    if ta:  # same tag: same sighting if near each other (labels repeat across the sheet)
        return iou(a.box, b.box) > 0.2 or dist(a.box, b.box) < 0.75 * size
    if a.fields.get("valve_type") != b.fields.get("valve_type"):
        return iou(a.box, b.box) > 0.5
    return iou(a.box, b.box) > 0.3 or dist(a.box, b.box) < 0.4 * size


def _rank(d: Detection) -> tuple:
    return (d.fully_visible, d.confidence, key_tag(d) is not None)


def merge_detections(dets: list[Detection]) -> list[Item]:
    parent = list(range(len(dets)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(dets)):
        for j in range(i + 1, len(dets)):
            if dets[i].tile != dets[j].tile and _same(dets[i], dets[j]):
                parent[find(i)] = find(j)

    groups: dict[int, list[Detection]] = {}
    for i, d in enumerate(dets):
        groups.setdefault(find(i), []).append(d)

    items: list[Item] = []
    for group in groups.values():
        best = max(group, key=_rank)
        fields = dict(best.fields)
        for d in group:  # fill gaps from other sightings
            for k, v in d.fields.items():
                if v and not fields.get(k):
                    fields[k] = v
        pieces = [d for d in group if d is not best and _piece_of(d, best)]
        group_whole = [d for d in group if not any(d is p for p in pieces)]
        tags = {key_tag(d) for d in group_whole if key_tag(d)}
        tag, box, rebuilt = key_tag(best) or (best.tag and norm_tag(best.tag)), best.box, False
        if len(tags) > 1 and best.kind in ("line", "off_page"):
            text = tag
            for d in group_whole:
                text = text and key_tag(d) and join_cut_text(text, key_tag(d))
            if text:
                rebuilt = text != tag
                tag, tags = text, {text}
                if rebuilt:
                    for d in group:
                        box = union(box, d.box)
        item = Item(id="", kind=best.kind, tag=tag,
                    page=best.page, box=box, confidence=best.confidence, fields=fields,
                    sources=sorted({d.tile for d in group}))
        if len(tags) > 1:
            item.flags.append("tiles disagree: " + " / ".join(sorted(tags)))
            item.confidence = min(item.confidence, 0.4)
        if pieces and best.kind == "equipment":
            for d in pieces:
                item.box = union(item.box, d.box)
            item.flags.append("joined from pieces in several tiles")
        elif rebuilt:
            item.flags.append("label joined from two tiles")
        elif not best.fully_visible:
            item.flags.append("only seen cut by a tile edge")
        items.append(item)

    _name_interlocks(items)
    items.sort(key=lambda it: (it.page, it.kind, round(it.box[1] / 20), it.box[0]))
    counters: dict[str, int] = {}
    for it in items:
        prefix = {"instrument": "INS", "valve": "VLV", "line": "LIN", "equipment": "EQP",
                  "nozzle": "NOZ", "off_page": "OPC"}.get(it.kind, "OTH")
        counters[prefix] = counters.get(prefix, 0) + 1
        it.id = f"{prefix}-{counters[prefix]:04d}"
    return items


def _name_interlocks(items: list[Item]) -> None:
    """A bare diamond whose letter is hidden by a signal line, but whose number belongs to an interlock
    read elsewhere on the sheet, is that interlock."""
    known = {it.tag for it in items if it.kind == "instrument" and it.fields.get("letters") == "I"}
    for it in items:
        symbol, number = (it.fields.get("symbol") or "").lower(), it.fields.get("number")
        if (it.kind == "instrument" and not it.fields.get("letters") and "diamond" in symbol
                and "square" not in symbol and norm_tag(f"I-{number}") in known):
            it.tag, it.fields["letters"] = norm_tag(f"I-{number}"), "I"
            it.confidence = max(it.confidence, 0.6)
            it.flags.append("letter not legible, taken as interlock I")


def snap_instruments(items: list[Item], shapes: list[Shape]) -> None:
    """Replace each instrument's model box with the vector bubble it sits on."""
    if not shapes:
        return
    taken: set[int] = set()
    for it in items:
        if it.kind != "instrument":
            continue
        w = max(it.box[2] - it.box[0], it.box[3] - it.box[1], 1.0)
        zone = expand(it.box, 1.8)
        best, best_d = None, None
        for idx, s in enumerate(shapes):
            if idx in taken or s.kind != "circle" and "square" not in (it.fields.get("symbol") or "").lower():
                continue
            cx, cy = center(s.box)
            if not contains_point(zone, cx, cy) or not (0.4 * w <= s.size <= 2.5 * w):
                continue
            d = dist(s.box, it.box)
            if best_d is None or d < best_d:
                best, best_d = idx, d
        if best is None:
            continue
        taken.add(best)
        box = shapes[best].box
        it.fields["bubble_size"] = round(shapes[best].size, 2)
        # circle in square: use the square so the highlight matches what the engineer sees
        for s in shapes:
            if s.kind == "square" and contains_point(s.box, *center(box)) and 0.9 <= s.size / shapes[best].size <= 1.3:
                box = union(box, s.box)
                break
        it.box, it.located_by = box, "vector"


@dataclass
class Table:
    page: int
    box: Box
    title: str | None
    columns: list[str]
    rows: list[list[str]]
    sources: list[str]


def merge_tables(tables: list[TableDetection]) -> list[Table]:
    out: list[Table] = []
    for t in sorted(tables, key=lambda t: (not t.fully_visible, -len(t.rows))):
        match = next((o for o in out if o.page == t.page and
                      (iou(o.box, t.box) > 0.1 or (t.title and o.title == t.title))), None)
        if match is None:
            out.append(Table(t.page, t.box, t.title, t.columns, [list(r) for r in t.rows], [t.tile]))
            continue
        seen = {tuple(r) for r in match.rows}
        for r in t.rows:
            if tuple(r) not in seen and not any(tuple(r)[:1] == x[:1] and len(r) <= len(x) for x in seen):
                match.rows.append(list(r))
                seen.add(tuple(r))
        match.box = union(match.box, t.box)
        match.sources.append(t.tile)
    return out
