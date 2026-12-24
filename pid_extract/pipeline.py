"""End-to-end extraction: PDF -> tiles -> model reads -> merge/snap -> close-up repairs
-> lists -> checks -> run.json + Excel."""
from __future__ import annotations

import hashlib
import logging
import shutil
import time
from dataclasses import asdict
from pathlib import Path

from . import export, render, validate
from .config import Settings, price_for
from .extract import read_tiles
from .llm import LLM
from .merge import merge_detections, merge_tables, pair_valve_bubbles, snap_instruments
from .repair import find_suspects, find_valve_suspects, run_repairs
from .lists import build_lists
from .trace import trace_pdf
from .vector import read_vectors

log = logging.getLogger(__name__)


def estimate(pdf_path: str, settings: Settings, pages: list[int] | None = None) -> dict:
    doc = render.open_pdf(pdf_path)
    pages = pages if pages is not None else list(range(len(doc)))
    n_tiles, tokens = 0, 0
    for p in pages:
        for t in render.make_tiles(doc, p, settings.dpi, settings.tile_px, settings.overlap_px):
            n_tiles += 1
            tokens += render.image_tokens(t.image) + 1800  # + prompt text
    pin, pout = price_for(settings.model)
    out_tokens = n_tiles * 3500
    usd = tokens * pin / 1e6 + out_tokens * pout / 1e6
    return {"pages": len(pages), "tiles": n_tiles, "est_input_tokens": tokens, "est_output_tokens": out_tokens,
            "est_usd_first_pass": round(usd, 2), "model": settings.model}


def run(pdf_path: str, out_dir: Path, llm: LLM, settings: Settings, pages: list[int] | None = None,
        tile_filter: set[str] | None = None, repair: bool = True, progress=print) -> dict:
    t0 = time.time()
    doc = render.open_pdf(pdf_path)
    pages = pages if pages is not None else list(range(len(doc)))
    out_dir.mkdir(parents=True, exist_ok=True)

    all_dets, all_tables, tile_log, shapes_by_page, page_info = [], [], [], {}, []
    n_all = 0
    read_areas, tile_areas = {}, {}  # page -> parts of it that were read
    for p in pages:
        vec = read_vectors(pdf_path, p)
        shapes_by_page[p] = vec.shapes
        img = render.render_page(doc, p, settings.dpi)
        img_name = f"page_{p + 1}.png"
        img.save(out_dir / img_name, optimize=True)
        w, h = render.page_size(doc, p)
        page_info.append({"page": p, "width_pt": w, "height_pt": h, "image": img_name, "image_dpi": settings.dpi,
                          "vector": vec.is_vector, "vector_shapes": len(vec.shapes), "text_chars": vec.n_text_chars})
        tiles = render.make_tiles(doc, p, settings.dpi, settings.tile_px, settings.overlap_px)
        grid = (tiles[-1].row + 1, tiles[-1].col + 1)
        n_all += len(tiles)
        if tile_filter:
            tiles = [t for t in tiles if t.id in tile_filter]
        read_areas[p] = [t.box_pt for t in tiles]
        tile_areas[p] = [(t.box_pt, t.id) for t in tiles]
        progress(f"page {p + 1}: {len(tiles)} tiles, {len(vec.shapes)} vector shapes")

        def on_tile(tid, res):
            msg = res.error or f"{len(res.detections)} items, {len(res.tables)} tables"
            progress(f"  {tid}: {msg}  (spent ${llm.spend.usd:.3f})")

        results = read_tiles(llm, settings.model, tiles, settings.workers, on_tile, grid)
        for r in results:
            all_dets.extend(r.detections)
            all_tables.extend(r.tables)
            tile_log.append({"tile": r.tile, "items": len(r.detections), "tables": len(r.tables),
                             "notes": r.notes, "error": r.error})

    failed = [t for t in tile_log if t["error"]]
    if tile_log and len(failed) == len(tile_log):
        raise RuntimeError(f"No tile could be read. {failed[0]['error']}")

    items = merge_detections(all_dets)
    for p in pages:
        snap_instruments([i for i in items if i.page == p], shapes_by_page[p])
    progress(f"merged {len(all_dets)} sightings into {len(items)} items")

    if repair:
        suspects = (find_suspects(items, shapes_by_page, read_areas)
                    + find_valve_suspects(items, shapes_by_page, read_areas))
        progress(f"close-up pass: {len(suspects)} spots to re-read (limit {settings.max_repairs})")
        if suspects:
            new = run_repairs(llm, settings.repair_model, pdf_path, items, suspects, settings.repair_dpi,
                              settings.max_repairs, settings.workers)
            for k, it in enumerate(new, 1):
                it.id = f"{'VLV' if it.kind == 'valve' else 'INS'}-R{k:03d}"
            items.extend(new)
            progress(f"close-up pass added {len(new)} missed items")

    pair_valve_bubbles(items)
    tables = merge_tables(all_tables)
    bad = {t["tile"] for t in failed}
    readable = {p: [b for b, tid in areas if tid not in bad] for p, areas in tile_areas.items()}
    try:
        traced = trace_pdf(pdf_path, items, tables, readable)
    except Exception:  # the lists are still good without it
        log.exception("pipe tracing failed")
        traced = {}
    for p in pages:
        t = traced.get(p) or {"traced": False}
        progress(f"page {p + 1}: " + (f"pipes traced from {t['labels_placed']} line labels" if t["traced"]
                                      else "pipes not traced, keeping the model's reading"))
    lists = build_lists(items, tables)
    findings = validate.check(lists)
    digest = hashlib.sha256(Path(pdf_path).read_bytes()).hexdigest()[:12]
    result = {
        "meta": {"source": Path(pdf_path).name, "sha": digest, "created": time.strftime("%Y-%m-%d %H:%M"),
                 "model": settings.model, "repair_model": settings.repair_model, "dpi": settings.dpi,
                 "seconds": round(time.time() - t0, 1), "spend": llm.spend.as_dict(), "tiles": tile_log,
                 "traced": {str(p): t for p, t in traced.items()},
                 "partial": n_all > len(tile_log),
                 "read_areas": [{"page": p, "box": [round(v, 1) for v in b]} for p, bs in read_areas.items() for b in bs],
                 "demo": bool(getattr(llm, "demo", False))},
        "pages": page_info,
        "lists": lists,
        "findings": findings,
        "tables": [asdict(t) for t in tables],
        "items": [asdict(i) for i in items],
    }
    shutil.copyfile(pdf_path, out_dir / "source.pdf")  # the review screen renders from it
    export.save_run(out_dir, result)
    export.to_excel(result, out_dir / "lists.xlsx")
    progress(f"done in {result['meta']['seconds']}s, spent ${llm.spend.usd:.2f} "
             f"({llm.spend.calls} calls, {llm.spend.cached} from cache) -> {out_dir}")
    return result
