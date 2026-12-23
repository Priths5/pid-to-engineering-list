"""Command line:

  python -m pid_extract estimate drawing.pdf          # tiles and cost estimate, no API calls
  python -m pid_extract tiles drawing.pdf             # save tiles as PNGs to look at
  python -m pid_extract run drawing.pdf --tiles p1_r0_c0,p1_r1_c1   # try a couple of tiles first
  python -m pid_extract run drawing.pdf               # full run -> runs/<name>/run.json + lists.xlsx
  python -m pid_extract demo drawing.pdf              # same, with invented tags: no key, no cost
  python -m pid_extract serve                         # the web app
  python -m pid_extract spend                         # total spend so far from the ledger
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from . import render
from .config import Settings
from .llm import ClaudeLLM, total_ledger_usd
from .pipeline import estimate, run


def main(argv=None):
    ap = argparse.ArgumentParser(prog="pid_extract")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("estimate", "tiles", "run", "demo"):
        s = sub.add_parser(name)
        s.add_argument("pdf")
        s.add_argument("--pages", help="comma-separated page numbers, 1-based")
        s.add_argument("--dpi", type=int)
        s.add_argument("--model")
    sub.choices["demo"].add_argument("--out", help="output folder (default runs/<pdf name>-demo)")
    v = sub.add_parser("serve")
    v.add_argument("--port", type=int, default=8000)
    v.add_argument("--no-browser", action="store_true")
    r = sub.choices["run"]
    r.add_argument("--out", help="output folder (default runs/<pdf name>)")
    r.add_argument("--tiles", help="only these tile ids, e.g. p1_r0_c0,p1_r2_c3")
    r.add_argument("--no-repair", action="store_true")
    r.add_argument("--max-usd", type=float, help="stop calling the model past this spend")
    sub.choices["tiles"].add_argument("--out", default="runs/_tiles")
    sub.add_parser("spend")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    s = Settings()
    if getattr(a, "dpi", None):
        s.dpi = a.dpi
    if getattr(a, "model", None):
        s.model = s.repair_model = a.model
    if getattr(a, "max_usd", None):
        s.max_run_usd = a.max_usd
    pages = [int(p) - 1 for p in a.pages.split(",")] if getattr(a, "pages", None) else None

    if a.cmd == "spend":
        print(f"${total_ledger_usd(s.ledger_path):.2f} recorded in {s.ledger_path}")
    elif a.cmd == "estimate":
        print(json.dumps(estimate(a.pdf, s, pages), indent=2))
        print(f"ledger so far: ${total_ledger_usd(s.ledger_path):.2f}")
    elif a.cmd == "tiles":
        doc = render.open_pdf(a.pdf)
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        for p in pages if pages is not None else range(len(doc)):
            for t in render.make_tiles(doc, p, s.dpi, s.tile_px, s.overlap_px):
                t.image.save(out / f"{t.id}.png")
                print(t.id, t.image.size, [round(v) for v in t.box_pt])
    elif a.cmd == "serve":
        from .server import serve
        serve(a.port, not a.no_browser)
    elif a.cmd == "demo":
        from .demo import DemoLLM
        run(a.pdf, Path(a.out or f"runs/{Path(a.pdf).stem}-demo"), DemoLLM(a.pdf, s, pages), s, pages)
    elif a.cmd == "run":
        out = Path(a.out or f"runs/{Path(a.pdf).stem}")
        tiles = set(a.tiles.split(",")) if a.tiles else None
        run(a.pdf, out, ClaudeLLM(s), s, pages, tiles, repair=not a.no_repair)
        print(f"ledger total: ${total_ledger_usd(s.ledger_path):.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
