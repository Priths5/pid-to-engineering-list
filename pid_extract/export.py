"""Write a run to disk (JSON for the review app) and export lists to Excel."""
from __future__ import annotations

import json
import re
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

COLUMNS: dict[str, list[tuple[str, str]]] = {
    "instruments": [("tag", "Tag"), ("description", "Description"), ("variable", "Measured variable"),
                    ("letters", "Function letters"), ("loop", "Loop"), ("type", "Type"),
                    ("location", "Location / system"), ("symbol", "Symbol"), ("connected_to", "Connected to"),
                    ("line_number", "Line number"), ("size", "Size"), ("position", "Fail/lock position"),
                    ("notes", "Notes")],
    "valves": [("tag", "Tag"), ("valve_type", "Valve type"), ("size", "Size"), ("actuated", "Actuated"),
               ("position", "Fail/lock position"), ("line_number", "Line number"),
               ("connected_to", "Connected to"), ("notes", "Notes")],
    "lines": [("line_number", "Line number"), ("size", "Size"), ("fluid", "Fluid code"), ("area", "Area"),
              ("sequence", "Sequence"), ("pipe_class", "Pipe class"), ("from", "From"), ("to", "To"),
              ("notes", "Notes")],
    "equipment": [("tag", "Tag"), ("description", "Description"), ("data", "Data")],
    "nozzles": [("equipment", "Equipment"), ("nozzle", "Nozzle"), ("size", "Size"), ("service", "Service")],
    "tie_ins": [("reference", "Reference"), ("description", "Description"), ("line_number", "Line number")],
}
TITLES = {"instruments": "Instrument list", "valves": "Valve list", "lines": "Line list",
          "equipment": "Equipment list", "nozzles": "Nozzle list", "tie_ins": "Tie-ins"}
HEAD = PatternFill("solid", fgColor="1F3A5F")
STATUS_FILL = {"accepted": "E3F2E5", "edited": "FFF4D6", "rejected": "F8E0E0"}


def save_run(run_dir: Path, run: dict) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / "run.json"
    path.write_text(json.dumps(run, indent=1, default=str))
    return path


CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _append(ws, values) -> None:
    """Add a row as plain data: text off a drawing that starts with "=" must not become a formula."""
    ws.append([CONTROL.sub("", v) if isinstance(v, str) else v for v in values])
    for c in ws[ws.max_row]:
        if c.data_type == "f":
            c.data_type = "s"


def _location(row: dict) -> str:
    box = (row.get("occurrences") or [{}])[0].get("box")
    return f"{(box[0] + box[2]) / 2:.0f}, {(box[1] + box[3]) / 2:.0f}" if box else ""


def _changes(name: str, row: dict) -> str:
    """What the model read, for each cell the reviewer changed."""
    titles = dict(COLUMNS.get(name, []))
    return "; ".join(f"{titles.get(k, k)}: {_cell(v) or '(blank)'}" for k, v in (row.get("original") or {}).items())


def _traced(name: str, row: dict) -> str:
    """Values worked out by following the pipes, and why others are blank."""
    titles = dict(COLUMNS.get(name, []))
    return "; ".join(f"{titles.get(k, k)}: " + (f"{round(t['confidence'] * 100)}%, " if t["value"] else "blank, ") + t["how"]
                     for k, t in (row.get("trace") or {}).items())


def _cell(v):
    if isinstance(v, dict):
        return "; ".join(f"{k}: {x}" for k, x in v.items())
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, list):
        return "; ".join(map(str, v))
    return v


def _sheet_name(title: str, used: list[str], default: str = "Sheet") -> str:
    """A name Excel accepts: no \\ / ? * [ ] : or control characters, no apostrophe at either end,
    at most 31 characters, and unlike any in `used` (Excel ignores case)."""
    name = " ".join(re.sub(r"[\\/?*\[\]:\x00-\x1f]", " ", title).split())
    name = name.strip("' ")[:31].strip("' ") or default
    taken = {u.casefold() for u in used}
    unique, n = name, 2
    while unique.casefold() in taken:
        suffix = f" ({n})"
        unique = name[:31 - len(suffix)].rstrip("' ") + suffix
        n += 1
    return unique


def to_excel(run: dict, path):
    """`path` may be a file path or a binary buffer. Rejected rows go to a sheet of their own."""
    wb = Workbook()
    info = wb.active
    info.title = "Summary"
    info.append(["P&ID lists"])
    if run["meta"].get("demo"):
        info.append(["DEMO DATA: the tags are made up. Do not use."])
    _append(info, ["Source drawing", run["meta"]["source"]])
    info.append(["Extracted", run["meta"]["created"]])
    info.append(["Model", run["meta"]["model"]])
    info.append([])
    info.append(["List", "Rows", "Accepted", "Edited", "Pending", "Rejected"])
    for name, rows in run["lists"].items():
        counts = {s: sum(r["status"] == s for r in rows) for s in ("accepted", "edited", "pending", "rejected")}
        info.append([TITLES.get(name, name), len(rows), counts["accepted"], counts["edited"],
                     counts["pending"], counts["rejected"]])
    info["A1"].font = Font(bold=True, size=14)

    for name, rows in run["lists"].items():
        ws = wb.create_sheet(TITLES.get(name, name)[:31])
        cols = COLUMNS.get(name, [])
        header = ["Row"] + [c[1] for c in cols] + ["Status", "Confidence", "Page", "Location on sheet (x, y pt)",
                                                    "Seen", "Flags", "Traced along the pipes", "Model read (before edits)", "Reviewer note"]
        ws.append(header)
        for r in rows:
            if r["status"] == "rejected":
                continue
            occ = r.get("occurrences") or [{}]
            first = occ[0]
            _append(ws, [r["row_id"]] + [_cell(r.get(k)) for k, _ in cols] +
                      [r["status"], r.get("confidence"), (first.get("page", 0) + 1) if first else None, _location(r),
                       len(occ), "; ".join(r.get("flags", [])), _traced(name, r), _changes(name, r), r.get("review_note")])
            fill = STATUS_FILL.get(r["status"])
            if fill:
                for c in ws[ws.max_row]:
                    c.fill = PatternFill("solid", fgColor=fill)
        _style(ws)

    rejected = [(n, r) for n, rows in run["lists"].items() for r in rows if r["status"] == "rejected"]
    if rejected:
        ws = wb.create_sheet("Rejected rows")
        ws.append(["Row", "List", "Tag", "Details", "Page", "Location on sheet (x, y pt)", "Reviewer note"])
        for n, r in rejected:
            label = r.get("tag") or r.get("line_number") or r.get("nozzle") or r.get("reference")
            details = "; ".join(f"{t}: {_cell(r[k])}" for k, t in COLUMNS.get(n, []) if r.get(k))
            page = (r.get("occurrences") or [{}])[0].get("page")
            _append(ws, [r["row_id"], TITLES.get(n, n), label, details, None if page is None else page + 1,
                         _location(r), r.get("review_note")])
        _style(ws)
    if run.get("findings"):
        ws = wb.create_sheet("Drawing checks")
        ws.append(["Severity", "Check", "Finding", "Rows"])
        for f in run["findings"]:
            _append(ws, [f["severity"], f["check"], f["message"], ", ".join(f["rows"])])
        _style(ws)
    for t in run.get("tables", []):
        ws = wb.create_sheet(_sheet_name(f"Table {_sheet_name(t['title'] or '', [], 'untitled')}", wb.sheetnames))
        _append(ws, t["columns"])
        for r in t["rows"]:
            _append(ws, r)
        _style(ws)
    if isinstance(path, Path):
        path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def _style(ws):
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = HEAD
        c.alignment = Alignment(vertical="center", wrap_text=True)
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = ws.dimensions
    for i, col in enumerate(ws.columns, 1):
        width = max((len(str(c.value)) for c in col if c.value is not None), default=8)
        ws.column_dimensions[get_column_letter(i)].width = min(max(10, width + 2), 60)
