"""The engineer's review, kept apart from the model's output.

run.json is never changed after extraction. Every accept, reject, edit and added row goes to
review.json beside it, and `merged()` lays the one over the other. The original model value of an
edited cell is therefore always available, and undo is just putting back the previous entry."""
from __future__ import annotations

import copy
import json
import os
import re
import threading
from pathlib import Path

from . import isa, validate
from .export import COLUMNS
from .lists import parse_line_number

STATUSES = ("pending", "accepted", "edited", "rejected")
MAX_TEXT = 2000
_lock = threading.RLock()


class ReviewError(ValueError):
    """The request does not fit this run (unknown row, field or status)."""


def _write_atomic(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _text(value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ReviewError("Cell values must be text.")
    value = " ".join(value.split())
    if len(value) > MAX_TEXT:
        raise ReviewError(f"Text is longer than {MAX_TEXT} characters.")
    return value or None


def _rederive(name: str, row: dict, changed: set[str]) -> None:
    """After a tag or line number is corrected, refresh the fields that were decoded from it,
    except any the engineer typed."""
    if name == "instruments" and changed & {"tag", "letters"}:
        letters, number = isa.split_tag(row["tag"])
        if "letters" in changed:
            letters = (row["letters"] or "").upper() or None
        new = {"letters": letters, "description": isa.describe(letters), "variable": isa.variable(letters)}
        if "tag" in changed:
            digits = re.match(r"\d+", number or "")
            new["loop"] = digits.group(0) if digits else None
    elif name == "lines" and "line_number" in changed:
        new = {k: v for k, v in parse_line_number(row["line_number"]).items() if k != "parsed"}
    else:
        return
    for k, v in new.items():
        if k not in changed:
            row[k] = v


class Review:
    def __init__(self, run_dir: Path):
        self.dir = run_dir
        self.path = run_dir / "review.json"

    def run(self) -> dict:
        return json.loads((self.dir / "run.json").read_text(encoding="utf-8"))

    def load(self) -> dict:
        if self.path.exists():
            return json.loads(self.path.read_text(encoding="utf-8"))
        return {"version": 1, "next_added": 1, "rows": {}, "added": []}

    def merged(self) -> dict:
        """The run with the review applied. Checks are recomputed, so fixing a row clears its finding."""
        with _lock:
            run, rev = self.run(), self.load()
        for name in COLUMNS:
            run["lists"].setdefault(name, [])
        for a in rev["added"]:
            row = {k: None for k, _ in COLUMNS[a["list"]]}
            row.update({"row_id": a["row_id"], "status": "edited", "confidence": None, "added": True,
                        "flags": ["added by reviewer"],
                        "occurrences": [{"item_id": a["row_id"], "page": a["page"], "box": a["box"],
                                         "located_by": "reviewer", "sources": []}]})
            run["lists"][a["list"]].append(row)
        for name, rows in run["lists"].items():
            for row in rows:
                entry = rev["rows"].get(row["row_id"])
                row["entry"], row["original"] = entry, {}
                if not entry:
                    continue
                edits = entry.get("edits") or {}
                before = dict(row)
                row.update(edits)
                _rederive(name, row, set(edits))
                if not row.get("added"):
                    row["original"] = {k: before.get(k) for k, _ in COLUMNS.get(name, []) if before.get(k) != row.get(k)}
                row["status"] = entry["status"]
                row["review_note"] = entry.get("note")
        live = {n: [copy.deepcopy(r) for r in rows if r["status"] != "rejected"] for n, rows in run["lists"].items()}
        known = {r["row_id"] for rows in run["lists"].values() for r in rows}
        run["findings"] = validate.check(live) + [
            {**f, "rows": [i for i in f["rows"] if i in known]} for f in rev.get("findings", [])]
        return run

    def _find(self, run: dict, row_id: str) -> tuple[str, dict]:
        for name, rows in run["lists"].items():
            for r in rows:
                if r["row_id"] == row_id:
                    return name, r
        raise ReviewError(f"No row {row_id} in this run.")

    def set_row(self, row_id: str, status: str, edits: dict, note: str | None) -> None:
        if status not in STATUSES:
            raise ReviewError(f"Unknown status {status!r}.")
        with _lock:
            rev = self.load()
            added = next((a for a in rev["added"] if a["row_id"] == row_id), None)
            if added:
                name, original = added["list"], {}
            else:
                name, original = self._find(self.run(), row_id)
            allowed = {k for k, _ in COLUMNS.get(name, [])} - {"data", "actuated"}
            if set(edits) - allowed:
                raise ReviewError(f"Cannot edit {', '.join(sorted(set(edits) - allowed))}.")
            clean = {k: _text(v) for k, v in edits.items()}
            if not added:
                clean = {k: v for k, v in clean.items() if v != original.get(k)}
            if status != "rejected":
                if clean or added:
                    status = "edited"
                elif status == "edited":
                    status = "pending"
            entry = {"status": status, "edits": clean, "note": _text(note)}
            if status == "pending" and not clean and not entry["note"]:
                rev["rows"].pop(row_id, None)
            else:
                rev["rows"][row_id] = entry
            _write_atomic(self.path, rev)

    def add_row(self, name: str, page: int, box: list[float]) -> str:
        if name not in COLUMNS:
            raise ReviewError(f"No list called {name!r}.")
        with _lock:
            run, rev = self.run(), self.load()
            info = next((p for p in run["pages"] if p["page"] == page), None)
            if info is None:
                raise ReviewError("That page is not in this run.")
            x0, x1 = sorted(min(max(v, 0), info["width_pt"]) for v in (box[0], box[2]))
            y0, y1 = sorted(min(max(v, 0), info["height_pt"]) for v in (box[1], box[3]))
            if not (x1 - x0 >= 1 and y1 - y0 >= 1):
                raise ReviewError("The box is too small, or outside the page.")
            row_id = f"ADD-{rev['next_added']:03d}"
            rev["next_added"] += 1
            rev["added"].append({"list": name, "row_id": row_id, "page": page,
                                 "box": [round(v, 2) for v in (x0, y0, x1, y1)]})
            _write_atomic(self.path, rev)
            return row_id

    def add_finding(self, severity: str, message: str, row_ids: list[str]) -> None:
        """A check the engineer adds, for example one the assistant raised."""
        message = _text(message)
        if severity not in ("warning", "info") or not message:
            raise ReviewError("A check needs a severity and a message.")
        with _lock:
            known = {r["row_id"] for rows in self.merged()["lists"].values() for r in rows}
            if not row_ids or set(row_ids) - known:
                raise ReviewError("A check must point at rows in this run.")
            rev = self.load()
            found = rev.setdefault("findings", [])
            if any(f["message"] == message for f in found):
                return
            number = 1 + max((int(f["id"][4:]) for f in found), default=0)
            found.append({"id": f"CHK-{number:03d}", "severity": severity, "check": "added by reviewer",
                          "message": message, "rows": list(row_ids)})
            _write_atomic(self.path, rev)

    def remove_finding(self, finding_id: str) -> None:
        with _lock:
            rev = self.load()
            keep = [f for f in rev.get("findings", []) if f["id"] != finding_id]
            if len(keep) == len(rev.get("findings", [])):
                raise ReviewError("No such added check.")
            rev["findings"] = keep
            _write_atomic(self.path, rev)

    def remove_added(self, row_id: str) -> None:
        with _lock:
            rev = self.load()
            keep = [a for a in rev["added"] if a["row_id"] != row_id]
            if len(keep) == len(rev["added"]):
                raise ReviewError("Only rows added by a reviewer can be removed. Reject the row instead.")
            rev["added"] = keep
            rev["rows"].pop(row_id, None)
            _write_atomic(self.path, rev)
