"""Stage 4: turn merged items into engineering lists. Every row keeps the page and box
of each place it was seen, so the review screen can jump straight to it."""
from __future__ import annotations

import re
from collections import Counter, defaultdict

from . import isa
from .geometry import center, contains_point, gap
from .merge import Item, Table, norm_tag


def _occ(it: Item) -> dict:
    return {"item_id": it.id, "page": it.page, "box": [round(v, 2) for v in it.box],
            "located_by": it.located_by, "sources": it.sources}


def _base(row_id: str, items: list[Item]) -> dict:
    conf = min(it.confidence for it in items)
    flags = sorted({f for it in items for f in it.flags})
    trace = {}
    for it in items:
        for k, t in (it.fields.get("trace") or {}).items():
            if k not in trace or (t["value"] and not trace[k]["value"]):
                trace[k] = t
    return {"row_id": row_id, "status": "pending", "confidence": round(conf, 2), "flags": flags,
            "occurrences": [_occ(it) for it in items], "trace": trace}


def _f(items: list[Item], key: str):
    for it in items:
        v = it.fields.get(key)
        if v:
            return v
    return None


def _letters_number(it: Item) -> tuple[str | None, str | None]:
    L, N = it.fields.get("letters"), it.fields.get("number")
    if not (L and N):
        L2, N2 = isa.split_tag(it.tag)
        L, N = L or L2, N or N2
    return (L.upper() if L else None), N


MANUAL = r"\b(gate|ball|globe|butterfly|plug|needle|check|diaphragm valve|bow-tie)\b(?!.*actuat)"  # belongs in the valve list only


def instrument_list(items: list[Item]) -> list[dict]:
    groups: dict[str, list[Item]] = defaultdict(list)
    for it in items:
        L, _ = _letters_number(it)
        by_hand = L == "HV" and re.search(MANUAL, f"{it.fields.get('valve_type')} {it.fields.get('symbol')}", re.I)
        if not by_hand and (it.kind == "instrument" or (it.kind == "valve" and it.tag and isa.is_valve_tag(L))):
            groups[it.tag or it.id].append(it)
    rows = []
    for n, (tag, its) in enumerate(sorted(groups.items(), key=lambda kv: _sort_key(kv[0])), 1):
        L, N = _letters_number(its[0])
        symbol = _f(its, "symbol")
        row = _base(f"INST-{n:03d}", its)
        row.update({
            "tag": tag if not tag.startswith("INS-") else None,
            "letters": L, "loop": isa.loop_number(N),
            "description": isa.describe(L), "description_source": "derived from letters (ISA-5.1)",
            "variable": isa.variable(L),
            "type": "Valve" if its[0].kind == "valve" else "Instrument",
            "location": isa.location_from_symbol(symbol), "symbol": symbol,
            "connected_to": _f(its, "connected_to"), "line_number": _f(its, "line_number"),
            "size": _f(its, "size"), "position": _f(its, "position"),
            "notes": _f(its, "text_nearby"),
        })
        if row["tag"] is None:
            row["flags"].append("tag not readable")
        rows.append(row)
    return rows


def _sort_key(tag: str):
    L, N = isa.split_tag(tag)
    return (N or "~", L or tag)


def valve_list(items: list[Item]) -> list[dict]:
    rows, seen_tags = [], set()
    vitems = [it for it in items if it.kind == "valve" or not it.fields.get("valve_symbol") and
              (it.kind == "instrument" and isa.is_valve_tag(_letters_number(it)[0]))]
    vitems.sort(key=lambda it: (it.page, round(it.box[1] / 30), it.box[0]))
    for it in vitems:
        if it.tag and it.tag in seen_tags:
            continue
        if it.tag:
            seen_tags.add(it.tag)
        L, _ = _letters_number(it)
        vt = it.fields.get("valve_type") or (isa.SPECIAL.get(L or "") if it.tag else None)
        row = _base(f"VLV-{len(rows) + 1:03d}", [it])
        row.update({"tag": it.tag, "valve_type": vt, "symbol": it.fields.get("symbol"),
                    "size": it.fields.get("size"), "position": it.fields.get("position"),
                    "line_number": it.fields.get("line_number"), "connected_to": it.fields.get("connected_to"),
                    "actuated": bool(L and isa.is_valve_tag(L) and L not in ("HV", "PSV", "PRV", "TSV")
                                     and not re.search("relief|safety", vt or "", re.I)),
                    "notes": it.fields.get("text_nearby")})
        rows.append(row)
    return rows


SIZE_RE = re.compile(r'^(\d+(?:[./]\d+)?(?:[\s-]*\d/\d)?\s*(?:"|IN|MM)?|TBA|TBC)$', re.I)


def line_parts(tag: str) -> list[str]:
    return [t for t in re.split(r"-(?!\d/\d)|\s+(?![\d/]*\")", tag) if t]  # 1-1/2" is one part


def parse_line_number(tag: str | None) -> dict:
    """Best-effort split of a line number into size / fluid / area / sequence / class.
    Formats differ between projects, so anything unusual is kept raw and flagged."""
    out = {"size": None, "fluid": None, "area": None, "sequence": None, "pipe_class": None, "parsed": False}
    if not tag:
        return out
    toks = line_parts(tag)
    if len(toks) < 3:
        return out
    if SIZE_RE.match(toks[0]):
        out["size"], toks = toks[0], toks[1:]
    mixed = [t for t in toks if re.search(r"[A-Z]", t, re.I) and re.search(r"\d", t)]
    if not out["size"] and len(toks) > 3 and toks[-1].isdigit() and toks[-2] in mixed:  # nominal size at the end
        out["size"], toks = toks[-1], toks[:-1]
    # the class usually comes last; where a serial number does, it is the part that mixes letters and digits
    words = [t for t in toks if not t.isdigit()]
    out["pipe_class"] = toks[-1] if not toks[-1].isdigit() else words[-1] if len(words) > 1 else None
    middle = [t for t in toks if t != out["pipe_class"]]
    alpha = [t for t in middle if re.fullmatch(r"[A-Z]{1,4}\d?", t, re.I)]  # N2, HNO3
    nums = [t for t in middle if re.fullmatch(r"\d+[A-Z]?", t, re.I)]
    if alpha:
        out["fluid"] = alpha[0]
    if nums:
        seq = nums[-1] if toks[-1].isdigit() else max(nums, key=len)
        out["sequence"] = seq
        rest = [n for n in nums if n is not seq]
        out["area"] = rest[0] if rest else None
    out["parsed"] = bool(out["fluid"] and out["sequence"])
    return out


def line_list(items: list[Item]) -> list[dict]:
    groups: dict[str, list[Item]] = defaultdict(list)
    for it in items:
        if it.kind == "line" and it.tag:
            groups[it.tag].append(it)
    rows = []
    sized = Counter(len(line_parts(t)) for t in groups if parse_line_number(t)["size"])
    usual = next((n for n, k in sized.most_common(1) if k >= 3), None)
    for n, (tag, its) in enumerate(sorted(groups.items(), key=lambda kv: parse_line_number(kv[0])["sequence"] or kv[0]), 1):
        p = parse_line_number(tag)
        row = _base(f"LINE-{n:03d}", its)
        first, _, rest = tag.partition("-")
        if not p["size"] and len(line_parts(tag)) == usual:  # as long as its neighbours, so the size is there but garbled
            p = parse_line_number(rest)
            row["flags"].append(f"size not readable (read as {first})")
        row.update({"line_number": tag, **{k: v for k, v in p.items() if k != "parsed"},
                    "from": _f(its, "from"), "to": _f(its, "to"), "notes": _f(its, "text_nearby")})
        if not p["parsed"]:
            row["flags"].append("line number format not recognised; fields not split")
        rows.append(row)
    return rows


def equipment_list(items: list[Item], tables: list[Table]) -> list[dict]:
    groups: dict[str, list[Item]] = defaultdict(list)
    for it in items:
        if it.kind == "equipment" and it.tag:
            groups[it.tag].append(it)
    def internal(its: list[Item]) -> bool:  # a name without a number, inside other equipment: a baffle, weir...
        return not re.search(r"\d", its[0].tag) and all(any(
            o.tag != it.tag and o.page == it.page and contains_point(o.box, *center(it.box))
            for os in groups.values() for o in os) for it in its)

    for tag, its in groups.items():  # a tag in the header of a data table is not another place on the drawing
        drawn = [i for i in its if not any(t.page == i.page and contains_point(t.box, *center(i.box)) for t in tables)]
        groups[tag] = drawn or its
    rows = []
    for n, (tag, its) in enumerate(sorted(((t, i) for t, i in groups.items() if not internal(i)), key=lambda x: x[0]), 1):
        row = _base(f"EQ-{n:03d}", its)
        text = _f(its, "text_nearby")
        row.update({"tag": tag, "description": None if norm_tag(text) == tag or re.match(r"NOTES?\b", text or "", re.I) else text, "data": {}})
        rows.append(row)
    # attach key/value data tables (e.g. "EQUIPMENT DATA") to the equipment they name
    for t in tables:
        # one column can serve several items: "P-0301-02 / P-0301-03"
        named = {i: [r for r in rows if r["tag"] in [norm_tag(p) for p in [c, *c.split("/")]]] for i, c in enumerate(t.columns)}
        named = {i: rs for i, rs in named.items() if rs}
        if not t.rows or not (named or any(w in (t.title or "").upper() for w in ("EQUIPMENT", "DATA", "VESSEL"))):
            continue
        for i, owners in named.items():  # one column (or a few) per piece of equipment
            until = min((j for j, c in enumerate(t.columns) if j > i and (j in named or c == t.columns[0] or c.strip().endswith(("...", "…")))), default=len(t.columns))
            for r in t.rows:
                value = " / ".join(dict.fromkeys(c.strip() for c in r[i:until] if c.strip()))
                if r and r[0].strip() and value and "(cut" not in (r[0] + value).lower():
                    for row in owners:
                        row["data"].setdefault(r[0].strip(), value)
        if named:
            for row in (r for owners in named.values() for r in owners):
                row["description"] = row["description"] or next(
                    (v for k, v in row["data"].items() if k.lower() in ("description", "name", "service")), None)
            continue
        if len({r[0] for r in t.rows if r}) < len([r for r in t.rows if r and r[0].strip()]):
            continue  # several tables read as one: better no data than another item's
        data = {r[0]: " ".join(r[1:]) for r in ([t.columns] if len(t.columns) == 2 else []) + t.rows if len(r) >= 2}
        target = next((r for r in rows if any(r["tag"] and r["tag"] in v.replace(" ", "") for v in data.values())), None)
        if target:
            target["data"].update(data)
            target["occurrences"].append({"item_id": "table", "page": t.page, "box": [round(v, 2) for v in t.box],
                                          "located_by": "model", "sources": t.sources})
    return rows


def nozzle_owner(nozzle: Item, items: list[Item]) -> str | None:
    """The equipment a nozzle mark is written beside, if one is clearly the nearest."""
    near = sorted((gap(e.box, nozzle.box), e.tag) for e in items if e.kind == "equipment" and e.tag and e.page == nozzle.page)
    near = [x for x in near if x[1] != near[0][1] or x == near[0]]
    reach = 3 * max(nozzle.box[2] - nozzle.box[0], nozzle.box[3] - nozzle.box[1])
    return near[0][1] if near and near[0][0] <= reach and (len(near) == 1 or near[1][0] > 1.5 * near[0][0] + 1) else None


def nozzle_list(items: list[Item], tables: list[Table]) -> list[dict]:
    rows = []
    for t in tables:
        if "NOZZLE" not in (t.title or "").upper() and not any("NOZZLE" in c.upper() for c in t.columns):
            continue
        equip = re.search(r"NOZZLES?\s+(\S+)", (t.title or "").upper())
        for r in t.rows:
            if not r or not r[0].strip():
                continue
            rows.append({"row_id": f"NOZ-{len(rows) + 1:03d}", "status": "pending", "confidence": 0.8, "flags": [],
                         "equipment": equip.group(1) if equip else None, "nozzle": r[0],
                         "size": r[1] if len(r) > 1 else None, "service": " ".join(r[2:]) if len(r) > 2 else None,
                         "occurrences": [{"item_id": "table", "page": t.page, "box": [round(v, 2) for v in t.box],
                                          "located_by": "model", "sources": t.sources}]})
    def mark(tag: str) -> str:  # K3A/B/C, K3A and N8A-E all belong to one schedule entry
        return re.sub(r"\s+", "", tag.upper()).split("/")[0].rstrip("ABCDE-") or tag

    on_drawing: dict[str, list[Item]] = defaultdict(list)
    for it in items:
        if it.kind == "nozzle" and it.tag:
            on_drawing[it.tag].append(it)
    scheduled = {mark(row["nozzle"]) for row in rows}
    for row in rows:
        marks = [it for tag, its in on_drawing.items() if mark(tag) == mark(row["nozzle"]) for it in its]
        if not marks:  # the mark may have been read as the text beside a valve or instrument
            marks = [it for it in items if it.kind != "nozzle"
                     and norm_tag(it.fields.get("text_nearby")) == norm_tag(row["nozzle"])]
        row["occurrences"].extend(_occ(it) for it in marks)
        if on_drawing and not marks:
            row["flags"].append("nozzle not found on the drawing")
    owners: dict[tuple[str, str], list[Item]] = defaultdict(list)
    for tag, its in on_drawing.items():  # drawn, but in no schedule (or there is no schedule)
        for it in its:
            if mark(tag) not in scheduled:
                owners[nozzle_owner(it, items) or "", tag].append(it)
    for (equipment, tag), its in sorted(owners.items(), key=lambda kv: kv[0]):
        row = _base(f"NOZ-{len(rows) + 1:03d}", its)
        row.update({"equipment": equipment or None, "nozzle": tag, "size": _f(its, "size"), "service": _f(its, "text_nearby")})
        if scheduled:
            row["flags"].append("not in the nozzle schedule")
        rows.append(row)
    return rows


def offpage_list(items: list[Item]) -> list[dict]:
    rows = []
    for it in sorted((i for i in items if i.kind == "off_page"), key=lambda i: (i.page, i.box[0], i.box[1])):
        row = _base(f"TIE-{len(rows) + 1:03d}", [it])
        row.update({"reference": it.tag, "description": it.fields.get("text_nearby"),
                    "line_number": it.fields.get("line_number")})
        rows.append(row)
    return rows


def build_lists(items: list[Item], tables: list[Table]) -> dict[str, list[dict]]:
    return {
        "instruments": instrument_list(items),
        "valves": valve_list(items),
        "lines": line_list(items),
        "equipment": equipment_list(items, tables),
        "nozzles": nozzle_list(items, tables),
        "tie_ins": offpage_list(items),
    }
