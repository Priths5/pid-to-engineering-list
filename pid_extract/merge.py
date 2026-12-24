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
    if d.kind == "instrument":
        return instrument_tag(d)
    if d.kind == "valve" and d.tag:  # "PV 4712" is written like the instrument tags of its loop
        return norm_tag(re.sub(r"^([A-Za-z]{1,5})\s+(?=\d)", r"\1-", d.tag.strip()))
    return norm_tag(d.tag)


def printed(tag: str) -> str:
    """A line number as printed: some projects separate its parts with spaces, and case can matter."""
    t = tag.replace("″", '"').replace("”", '"').replace("“", '"')
    return " ".join(re.sub(r"\s*-\s*", "-", t).split())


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
    if a.kind != b.kind or a.page != b.page or not area(a.box):
        return False
    ta, tb = key_tag(a), key_tag(b)
    if a.kind == "valve":  # a tag cut short beside the same valve
        return not a.fully_visible and bool(ta and tb and ta != tb and ta in tb) and dist(a.box, b.box) < max(
            b.box[2] - b.box[0], b.box[3] - b.box[1], a.box[2] - a.box[0], a.box[3] - a.box[1])
    if a.fully_visible and not (a.kind == "line" and ta and tb and ta != tb and ta in tb):
        return False
    if a.kind == "equipment":  # a long vessel spans tiles: pieces overlap and line up along one axis
        if b.fully_visible or not intersection(a.box, b.box) or (ta and not (tb and tb != ta and ta in tb)):
            return False
        return any(abs(a.box[i] - b.box[i]) + abs(a.box[i + 2] - b.box[i + 2]) < 0.1 * (b.box[i + 2] - b.box[i])
                   for i in (0, 1))
    inside = intersection(a.box, b.box) >= 0.7 * area(a.box) and area(a.box) < 0.8 * area(b.box)
    if a.kind == "instrument":  # bubbles do not overlap, so a cut one on top of a whole one is the same bubble
        return b.fully_visible and ta != tb and intersection(a.box, b.box) >= 0.7 * area(a.box)
    return inside and a.kind in ("line", "off_page") and bool(ta and tb and ta in tb)


def _same(a: Detection, b: Detection) -> bool:
    if a.kind != b.kind or a.page != b.page:
        return False
    if _piece_of(a, b) or _piece_of(b, a):
        return True
    ta, tb = key_tag(a), key_tag(b)
    if ta and tb and ta != tb:
        return _cut_label(a, b)
    small = min(area(a.box), area(b.box))
    if a.kind == "valve" and not (ta and tb) and small > 0 and intersection(a.box, b.box) >= 0.7 * small:
        return True  # one box takes in the actuator, the other only the valve body
    if (ta is None) != (tb is None):
        # one tile read the tag, the other did not: same item only if boxes clearly overlap
        return iou(a.box, b.box) > 0.4
    size = max(a.box[2] - a.box[0], a.box[3] - a.box[1], b.box[2] - b.box[0], b.box[3] - b.box[1])
    if ta and a.kind in ("line", "off_page"):  # long labels stacked in a column can share a tag
        (ax, ay), (bx, by) = center(a.box), center(b.box)
        wide = a.box[2] - a.box[0] >= a.box[3] - a.box[1]
        thick = max(min(d.box[2] - d.box[0], d.box[3] - d.box[1]) for d in (a, b))
        along, across = (abs(ax - bx), abs(ay - by)) if wide else (abs(ay - by), abs(ax - bx))
        return iou(a.box, b.box) > 0.2 or (along < 0.75 * size and across < 0.75 * thick)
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

    pairs = [(i, j) for i in range(len(dets)) for j in range(i + 1, len(dets))
             if dets[i].tile != dets[j].tile and _same(dets[i], dets[j])]
    fits: dict[int, dict[str, float]] = {}  # a cut label can fit several whole ones: keep the one it lies on
    for i, j in pairs:
        for a, b in ((i, j), (j, i)):
            if dets[a].kind in ("line", "off_page") and not dets[a].fully_visible and dets[b].fully_visible and key_tag(dets[b]):
                on = fits.setdefault(a, {})
                on[key_tag(dets[b])] = max(on.get(key_tag(dets[b]), 0), intersection(dets[a].box, dets[b].box))
    for i, j in pairs:
        if not any(len(fits.get(a, ())) > 1 and key_tag(dets[b]) != max(fits[a], key=fits[a].get) for a, b in ((i, j), (j, i))):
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
        if item.kind in ("line", "off_page") and best.tag and norm_tag(best.tag) == item.tag:
            item.tag = printed(best.tag)
        items.append(item)

    names: dict[str, list[str]] = {}
    for it in items:  # one line number, one spelling
        if it.kind == "line" and it.tag:
            names.setdefault(norm_tag(it.tag), []).append(it.tag)
    for it in items:
        if it.kind == "line" and it.tag:
            it.tag = max(set(names[norm_tag(it.tag)]), key=lambda t: (names[norm_tag(it.tag)].count(t), t))
    _name_valves(items)
    _drop_cut_tags(items)
    _drop_class_notes(items)
    _name_interlocks(items)
    _split_numbers(items)
    items.sort(key=lambda it: (it.page, it.kind, round(it.box[1] / 20), it.box[0]))
    counters: dict[str, int] = {}
    for it in items:
        prefix = {"instrument": "INS", "valve": "VLV", "line": "LIN", "equipment": "EQP",
                  "nozzle": "NOZ", "off_page": "OPC"}.get(it.kind, "OTH")
        counters[prefix] = counters.get(prefix, 0) + 1
        it.id = f"{prefix}-{counters[prefix]:04d}"
    return items


def _drop_cut_tags(items: list[Item]) -> None:
    """A tag cut by a tile edge (HV-0301-1) beside the whole tag it is the start of (HV-0301-12)."""
    def cut(it):
        return it.kind in ("instrument", "valve", "line") and it.tag and "only seen cut by a tile edge" in it.flags

    def side(it):
        return max(it.box[2] - it.box[0], it.box[3] - it.box[1])

    whole = [it for it in items if it.kind in ("instrument", "valve") and it.tag and not cut(it)]
    items[:] = [it for it in items if not cut(it) or not any(
        w.page == it.page and w.tag != it.tag and w.tag.startswith(it.tag) and dist(w.box, it.box) < 1.5 * max(side(it), side(w))
        for w in whole)]


def _name_valves(items: list[Item]) -> None:
    """A tag such as CH-0301-03 listed as a line, on a sheet where CH- tags are written on valves, is a valve's."""
    def start(tag):
        m = re.match(r"([A-Z]{1,4})-\d", tag or "")
        return m.group(1) if m else None

    kinds: dict[str, list[str]] = {}
    for it in items:
        if start(it.tag) and it.kind in ("valve", "equipment", "instrument"):
            kinds.setdefault(start(it.tag), []).append(it.kind)
    for it in list(items):
        seen = kinds.get(start(it.tag), []) if it.kind == "line" else []
        if seen.count("valve") >= 2 and seen.count("valve") > 0.8 * len(seen):
            types = [v.fields.get("valve_type") for v in items if v.kind == "valve" and start(v.tag) == start(it.tag)]
            usual = max(set(types), key=lambda t: (types.count(t), str(t)))
            size = max(it.box[2] - it.box[0], it.box[3] - it.box[1])
            bare = [v for v in items if v.kind == "valve" and not v.tag and v.page == it.page and dist(v.box, it.box) < size
                    and v.fields.get("valve_type") == usual]
            if bare:
                min(bare, key=lambda v: dist(v.box, it.box)).tag = it.tag
                items.remove(it)
            else:
                it.kind, it.fields["valve_type"] = "valve", usual


def _drop_class_notes(items: list[Item]) -> None:
    """Piping classes and sizes noted beside a valve look like short line numbers. Where the line numbers
    of the sheet have three parts or more, a label with only one or two is not one of them."""
    parts = {id(it): len(re.split(r"[-\s]+", it.tag)) for it in items if it.kind == "line" and it.tag}
    if sum(n >= 3 for n in parts.values()) >= max(3, len(parts) / 2):
        items[:] = [it for it in items if parts.get(id(it), 3) >= 3]
        # Tags of hoses, valves and other items (SP-0301-02) next to full numbers (1/2"-P-HC3-0301-02)
        size = re.compile(r'(\d[\d./-]*\s?("|mm|in\b)|TB[AC]\b)', re.I)
        full = [it for it in items if it.kind == "line" and it.tag and size.match(it.tag)]
        usual = min((parts[id(it)] for it in full), default=0)
        if len(full) > 0.5 * sum(it.kind == "line" for it in items):
            items[:] = [it for it in items if it.kind != "line" or not it.tag or size.match(it.tag) or parts[id(it)] >= usual]
        for it in items:
            if it.fields.get("line_number") and len(re.split(r"[-\s]+", it.fields["line_number"])) < 3:
                it.fields["line_number"] = None


def _split_numbers(items: list[Item]) -> None:
    """A bubble with its number on two lines (0301 over 01) is read as 030101. Where other tags on the sheet
    are written with that first part on its own (HV-0301-06), write the bubble's number the same way."""
    count: dict[str, int] = {}
    for it in items:
        m = re.fullmatch(r"[A-Z]{1,5}-(\d{3,5})-\d{1,3}", it.tag or "")
        if m:
            count[m.group(1)] = count.get(m.group(1), 0) + 1
    for it in items:
        number = str(it.fields.get("number") or "")
        for first, n in count.items():
            m = re.fullmatch(rf"([A-Z]{{1,5}})-({first})(\d{{2,3}}[A-Z]?)", it.tag or "")
            if it.kind == "valve" and n >= 3 and m:
                it.tag = "-".join(m.groups())
            if it.kind == "instrument" and n >= 3 and re.fullmatch(first + r"[\s/]*\d{2,3}[A-Z]?", number):
                it.fields["number"] = f"{first}-{number[len(first):].strip(' /')}"
                it.tag = norm_tag(f"{it.fields.get('letters')}-{it.fields['number']}")
                break


def pair_valve_bubbles(items: list[Item]) -> None:
    """Some drawings write a valve's tag in a bubble beside it. The bubble and the symbol are one valve."""
    bubbles = [i for i in items if i.kind == "instrument" and i.tag and re.match(r"[A-Z]*V-", i.tag)
               and any(w in (i.fields.get("symbol") or "").lower() for w in ("circle", "bubble", "oval"))]
    named = {i.tag: i for i in items if i.kind == "valve" and i.tag}
    bare = [i for i in items if i.kind == "valve" and not i.tag]
    near = sorted(((dist(b.box, v.box), b.id, v.id, b, v) for b in bubbles if b.tag not in named for v in bare if v.page == b.page
                   and dist(b.box, v.box) < 2.3 * max(b.box[2] - b.box[0], b.box[3] - b.box[1])), key=lambda x: x[:3])
    options: dict[str, list[Item]] = {}
    for _, bid, _, _, v in near:
        options.setdefault(bid, []).append(v)
    holder: dict[str, Item] = {}

    def place(b: Item, tried: set[str]) -> bool:
        """Give the bubble a symbol, moving another bubble to its next choice where that lets both have one."""
        for v in options[b.id]:
            if v.id not in tried:
                tried.add(v.id)
                if v.id not in holder or place(holder[v.id], tried):
                    holder[v.id] = b
                    return True
        return False

    for _, _, _, b, _ in near:
        if all(h is not b for h in holder.values()):
            place(b, set())
    for v in bare:
        if v.id in holder:
            b = holder[v.id]
            v.tag, v.confidence = b.tag, min(b.confidence, v.confidence)
            named[b.tag] = v
            others = [dist(b.box, o.box) for o in options[b.id] if o is not v]
            if others and min(others) < 1.25 * dist(b.box, v.box):
                v.flags.append(f"tag taken from a bubble that is about as close to another valve: check {b.tag}")
    for b in bubbles:
        if b.tag in named:
            b.fields["valve_symbol"] = named[b.tag].id
            for k in ("size", "position", "line_number", "text_nearby"):
                named[b.tag].fields[k] = named[b.tag].fields.get(k) or b.fields.get(k)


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
                      (iou(o.box, t.box) > 0.5 or (iou(o.box, t.box) > 0.1 and o.columns == t.columns)
                       or (t.title and o.title == t.title))), None)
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
