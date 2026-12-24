"""Stage 1: read every tile with the model and convert its boxes to page coordinates."""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from .geometry import Box
from .llm import LLM, BudgetExceeded
from .prompts import SYSTEM, TILE_INSTRUCTIONS, TILE_TOOL
from .render import Tile

log = logging.getLogger(__name__)


@dataclass
class Detection:
    """One item as seen in one tile."""
    kind: str
    tag: str | None
    page: int
    box: Box
    tile: str
    fully_visible: bool
    confidence: float
    fields: dict = field(default_factory=dict)  # letters, number, symbol, size, position...


@dataclass
class TableDetection:
    page: int
    box: Box
    tile: str
    title: str | None
    columns: list[str]
    rows: list[list[str]]
    fully_visible: bool


@dataclass
class TileResult:
    tile: str
    detections: list[Detection]
    tables: list[TableDetection]
    notes: str | None = None
    error: str | None = None


def _clean(s):
    if isinstance(s, str):
        s = " ".join(s.split())
        return s or None
    return s


def _at_edge(box_px: list[float], w: int, h: int, margin: float = 2) -> bool:
    x0, y0, x1, y1 = (float(v) for v in box_px)
    return min(x0, x1, y0, y1) <= margin or max(x0, x1) >= w - margin or max(y0, y1) >= h - margin


def read_tile(llm: LLM, model: str, tile: Tile, rows: int, cols: int) -> TileResult:
    w, h = tile.image.size
    if tile.image.convert("L").getextrema()[0] > 245:  # nothing drawn here, so nothing to pay for
        return TileResult(tile.id, [], [], "empty")
    text = TILE_INSTRUCTIONS.format(tile_id=tile.id, w=w, h=h, row=tile.row + 1, rows=rows,
                                    col=tile.col + 1, cols=cols)
    out = llm.call_tool(model=model, system=SYSTEM, image_png=tile.png_bytes(), text=text,
                        tool=TILE_TOOL, max_tokens=16000, tag=f"tile:{tile.id}")
    dets: list[Detection] = []
    for it in out.get("items", []):
        try:
            box = tile.to_page(it["box"])
        except (KeyError, TypeError, ValueError):
            continue
        extra = {k: _clean(v) for k, v in it.items()
                 if k not in ("kind", "tag", "box", "fully_visible", "confidence")}
        tag = _clean(it.get("tag"))
        if it.get("kind") == "line":  # the label is the line's tag, whichever field it came back in
            tag = tag or extra.pop("line_number", None)
        dets.append(Detection(kind=it.get("kind", "other"), tag=tag, page=tile.page,
                              box=box, tile=tile.id,
                              fully_visible=bool(it.get("fully_visible", True)) and not _at_edge(it["box"], w, h),
                              confidence=float(it.get("confidence", 0.5)), fields=extra))
    tables = []
    for t in out.get("tables", []):
        try:
            tables.append(TableDetection(tile.page, tile.to_page(t["box"]), tile.id, _clean(t.get("title")),
                                         [str(c) for c in t.get("columns", [])],
                                         [[str(c) for c in r] for r in t.get("rows", [])],
                                         bool(t.get("fully_visible", True))))
        except (KeyError, TypeError, ValueError):
            continue
    notes = "; ".join(filter(None, [out.get("notes"), *out.get("warnings", [])])) or None
    return TileResult(tile.id, dets, tables, notes)


def read_tiles(llm: LLM, model: str, tiles: list[Tile], workers: int = 4, progress=None,
               grid: tuple[int, int] | None = None) -> list[TileResult]:
    """grid is (rows, cols) of the whole sheet, needed when tiles is only part of it."""
    if not tiles:
        return []
    rows, cols = grid or (max(t.row for t in tiles) + 1, max(t.col for t in tiles) + 1)
    results: list[TileResult] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(read_tile, llm, model, t, rows, cols): t for t in tiles}
        for fut in as_completed(futs):
            t = futs[fut]
            try:
                results.append(fut.result())
            except BudgetExceeded as e:
                results.append(TileResult(t.id, [], [], error=str(e)))
            except Exception as e:  # keep going; the tile is reported as failed
                log.exception("tile %s failed", t.id)
                results.append(TileResult(t.id, [], [], error=f"{type(e).__name__}: {e}"))
            if progress:
                progress(t.id, results[-1])
    return sorted(results, key=lambda r: r.tile)
