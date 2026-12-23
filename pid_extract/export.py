"""Write a run to disk (JSON for the review app) and export lists to Excel."""
from __future__ import annotations

import json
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


def _cell(v):
    if isinstance(v, dict):
        return "; ".join(f"{k}: {x}" for k, x in v.items())
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, list):
        return "; ".join(map(str, v))
    return v


def to_excel(run: dict, path: Path, include_rejected: bool = False) -> Path:
    wb = Workbook()
    info = wb.active
    info.title = "Summary"
    info.append(["P&ID lists"])
    info.append(["Source drawing", run["meta"]["source"]])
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
                                                    "Seen", "Flags", "Reviewer note"]
        ws.append(header)
        for r in rows:
            if r["status"] == "rejected" and not include_rejected:
                continue
            occ = r.get("occurrences") or [{}]
            first = occ[0]
            loc = ""
            if first.get("box"):
                b = first["box"]
                loc = f"{(b[0] + b[2]) / 2:.0f}, {(b[1] + b[3]) / 2:.0f}"
            ws.append([r["row_id"]] + [_cell(r.get(k)) for k, _ in cols] +
                      [r["status"], r.get("confidence"), (first.get("page", 0) + 1) if first else None, loc,
                       len(occ), "; ".join(r.get("flags", [])), r.get("review_note")])
            fill = STATUS_FILL.get(r["status"])
            if fill:
                for c in ws[ws.max_row]:
                    c.fill = PatternFill("solid", fgColor=fill)
        _style(ws)

    if run.get("findings"):
        ws = wb.create_sheet("Drawing checks")
        ws.append(["Severity", "Check", "Finding", "Rows"])
        for f in run["findings"]:
            ws.append([f["severity"], f["check"], f["message"], ", ".join(f["rows"])])
        _style(ws)
    for t in run.get("tables", []):
        ws = wb.create_sheet(("Table " + (t["title"] or "untitled"))[:31])
        ws.append(t["columns"])
        for r in t["rows"]:
            ws.append(r)
        _style(ws)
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
