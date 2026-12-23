"""Stage 5: rule checks on the extracted lists. These catch extraction mistakes and
genuine drawing issues alike; each finding points at the rows involved."""
from __future__ import annotations

import re
from collections import defaultdict

from . import isa


def _finding(severity: str, check: str, message: str, rows: list[str]) -> dict:
    return {"severity": severity, "check": check, "message": message, "rows": rows}


TAG_IN_TEXT = re.compile(r"\b([A-Z]{1,5})[-\s]?(\d{3,6}[A-Z]?)\b")


def check(lists: dict[str, list[dict]]) -> list[dict]:
    out: list[dict] = []
    inst = lists["instruments"]
    by_tag = {r["tag"]: r for r in inst if r["tag"]}
    loops: dict[str, list[dict]] = defaultdict(list)
    for r in inst:
        if r["loop"]:
            loops[r["loop"]].append(r)

    # 1. Instruments named in tables (e.g. nozzle schedule) but not found on the drawing
    for noz in lists["nozzles"]:
        for L, N in TAG_IN_TEXT.findall(noz.get("service") or ""):
            tag = f"{L}-{N}"
            if tag not in by_tag:
                out.append(_finding("warning", "table vs drawing",
                                    f"Nozzle {noz['nozzle']} lists {tag}, which was not found on the drawing.",
                                    [noz["row_id"]]))
            else:
                by_tag[tag].setdefault("cross_checked", []).append(f"nozzle {noz['nozzle']}")

    # 2. Control loops: controller without measurement, final element without controller
    for loop, rows in loops.items():
        letters = {r["letters"] or "" for r in rows}
        ids = [r["row_id"] for r in rows]
        has = lambda pred: any(pred(L) for L in letters)  # noqa: E731
        if has(lambda L: len(L) >= 2 and L.endswith("C") or "IC" in L):
            if not has(lambda L: "T" in L[1:] or L[1:2] in ("E", "G")):
                out.append(_finding("warning", "loop completeness",
                                    f"Loop {loop} has a controller but no transmitter/element was found.", ids))
            if not has(lambda L: L.endswith("V") or L in ("SDV", "BDV", "XV")) and not has(lambda L: L.endswith("Y")):
                out.append(_finding("info", "loop completeness",
                                    f"Loop {loop} has a controller but no valve or output found in the same loop.", ids))
        if has(lambda L: L in ("SDV", "BDV", "ESDV", "XV")):
            if not has(lambda L: L.startswith("ZS")):
                out.append(_finding("info", "on-off valve", f"Loop {loop}: on-off valve without position switches.", ids))
            if not has(lambda L: L == "SY" or L.endswith("Y")):
                out.append(_finding("warning", "on-off valve",
                                    f"Loop {loop}: on-off valve without a solenoid (SY) or logic output shown.", ids))

    # 3. Actuated valves without a fail position
    for v in lists["valves"]:
        if v["actuated"] and not v["position"] and (v["tag"] or "").split("-")[0] not in ("PSV", "PRV"):
            out.append(_finding("warning", "fail position", f"{v['tag']}: actuated valve with no fail position.",
                                [v["row_id"]]))

    # 4. Values still to be confirmed (TBA/TBC/HOLD)
    for name, rows in lists.items():
        for r in rows:
            vals = " ".join(str(v) for k, v in r.items() if isinstance(v, str))
            if re.search(r"\b(TBA|TBC|HOLD)\b", vals):
                out.append(_finding("info", "open values", f"{name[:-1]} {r.get('tag') or r.get('line_number') or r['row_id']}"
                                    " has values marked TBA/TBC/HOLD.", [r["row_id"]]))

    # 5. Line numbers: same sequence with different sizes or classes
    seq: dict[str, list[dict]] = defaultdict(list)
    for r in lists["lines"]:
        if r.get("sequence"):
            seq[r["sequence"]].append(r)
    for s, rows in seq.items():
        if len(rows) > 1:
            out.append(_finding("warning", "line numbers",
                                f"Sequence {s} appears with different line numbers: "
                                + ", ".join(r["line_number"] for r in rows), [r["row_id"] for r in rows]))

    # 6. Field instruments drawn more than once (shared displays may repeat; field devices should not)
    for r in inst:
        if r["location"] == "Field" and len(r["occurrences"]) > 1:
            out.append(_finding("info", "duplicate tag",
                                f"{r['tag']} appears {len(r['occurrences'])} times; check it is one device.", [r["row_id"]]))

    # 7. Unreadable or unrecognised letter codes
    for r in inst:
        if r["letters"] and not isa.describe(r["letters"]):
            out.append(_finding("warning", "tag format", f"{r['tag']}: letters not recognised.", [r["row_id"]]))
    return out
