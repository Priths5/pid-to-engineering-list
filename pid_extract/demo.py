"""A stand-in model for trying the app without a key or any spend.

It does not read the drawing. It puts invented tags on the bubble-shaped symbols the PDF contains
(or on a grid, for scans), so every screen has something to show. Runs made with it carry
meta.demo = true and the app labels them as made up."""
from __future__ import annotations

import re
from collections import Counter

from . import render
from .config import Settings
from .geometry import Box, center
from .llm import Spend
from .vector import read_vectors

LETTERS = ["PIT", "TIT", "LIC", "PG", "FIT", "SDV", "LG", "PSHH", "TI", "ZSL", "PIC", "SY", "LT", "PSV"]


def _bubbles(pdf: str, page: int, size: tuple[float, float]) -> list[Box]:
    circles = [s for s in read_vectors(pdf, page).shapes if s.kind == "circle"]
    groups = Counter(round(s.size) for s in circles)
    if groups:
        # the biggest common circle size: valve bodies are smaller, one-off circles are rare
        common = max(k for k, n in groups.items() if n >= max(3, 0.1 * len(circles))) \
            if max(groups.values()) >= 3 else max(groups)
        return [s.box for s in circles if abs(s.size - common) <= 1]
    w, h = size
    r = min(w, h) * 0.012
    return [(w * i / 8 - r, h * j / 6 - r, w * i / 8 + r, h * j / 6 + r) for i in range(2, 7) for j in range(2, 5)]


class DemoLLM:
    demo = True

    def __init__(self, pdf: str, settings: Settings, pages: list[int] | None = None):
        self.spend = Spend()
        self.tiles: dict[str, render.Tile] = {}
        self.items: dict[int, list[dict]] = {}
        doc = render.open_pdf(pdf)
        for p in pages if pages is not None else range(len(doc)):
            for t in render.make_tiles(doc, p, settings.dpi, settings.tile_px, settings.overlap_px):
                self.tiles[t.id] = t
            self.items[p] = self._invent(_bubbles(pdf, p, render.page_size(doc, p)), p)

    def _invent(self, bubbles: list[Box], page: int) -> list[dict]:
        items = []
        for k, b in enumerate(sorted(bubbles, key=lambda b: (round(b[0] / 200), b[1]))):
            letters, number = LETTERS[k % len(LETTERS)], f"{page + 1}9{k // 3 + 1:03d}"
            w, (cx, cy) = b[2] - b[0], center(b)
            items.append({"kind": "instrument", "letters": letters, "number": number, "tag": f"{letters}-{number}",
                          "symbol": "circle", "box": b, "confidence": 0.45 if k % 11 == 4 else 0.93,
                          "missed": k % 9 == 7})
            if k % 3 == 0:
                items.append({"kind": "valve", "tag": None, "symbol": "ball valve",
                              "valve_type": ["ball", "gate", "check"][k // 3 % 3], "size": ['3/4"', '2"', '4"'][k // 3 % 3],
                              "position": "LO" if k % 2 else None, "box": (cx - w / 2, b[3] + 4, cx + w / 2, b[3] + 4 + w / 2),
                              "confidence": 0.88})
            if k % 4 == 1:
                items.append({"kind": "line", "tag": f'{["2", "6", "TBA"][k // 4 % 3]}{"" if k // 4 % 3 == 2 else chr(34)}-DM-{page + 1}0-9{k:04d}-XX1',
                              "symbol": "line", "box": (cx + w, cy - w / 6, cx + 4 * w, cy + w / 6), "confidence": 0.9})
            if k in (2, 9):
                items.append({"kind": "off_page", "tag": f"DEMO-PID-{k:03d}", "symbol": "arrow",
                              "text_nearby": "To invented destination", "box": (cx - 2 * w, cy - w, cx - w, cy - w / 2),
                              "confidence": 0.9})
            if k == 5:
                items.append({"kind": "equipment", "tag": f"DEMO-V{page + 1}01", "symbol": "vessel",
                              "text_nearby": "Invented vessel", "box": (cx - 2 * w, cy + w, cx + 2 * w, cy + 2 * w),
                              "confidence": 0.95})
        return items

    def call_tool(self, *, model, system, image_png, text, tool, max_tokens, tag) -> dict:
        self.spend.calls += 1
        if tool["name"] == "read_valve":
            return {"is_valve": False, "tag": None, "symbol": "other", "valve_type": None, "size": None,
                    "position": None, "confidence": 0.9}
        if tag.startswith("repair:"):
            page, x, y = map(int, re.fullmatch(r"repair:p(\d+):(-?\d+),(-?\d+)", tag).groups())
            near = min((i for i in self.items[page - 1] if i["kind"] == "instrument"),
                       key=lambda i: abs(i["box"][0] - x) + abs(i["box"][1] - y), default=None)
            if near is None or abs(near["box"][0] - x) + abs(near["box"][1] - y) > near["box"][2] - near["box"][0]:
                return {"is_instrument": False, "letters": None, "number": None, "symbol": "other",
                        "box": [0, 0, 1, 1], "confidence": 0.9}
            return {"is_instrument": True, "letters": near["letters"], "number": near["number"], "symbol": "circle",
                    "box": [0, 0, 1, 1], "confidence": 0.7}
        tile = self.tiles[tag.removeprefix("tile:")]
        x0, y0, x1, y1 = tile.box_pt
        out = []
        for i in self.items[tile.page]:
            b = i["box"]
            if i.get("missed") or not (x0 <= b[0] and y0 <= b[1] and b[2] <= x1 and b[3] <= y1):
                continue
            px = [(b[0] - x0) * tile.scale, (b[1] - y0) * tile.scale, (b[2] - x0) * tile.scale, (b[3] - y0) * tile.scale]
            out.append({**{k: v for k, v in i.items() if k != "missed"}, "box": px, "fully_visible": True})
        tables = []
        if tile.row == 0 and tile.col == 0:
            tables.append({"title": "DEMO NOZZLES", "columns": ["Nozzle", "Size", "Service"],
                           "rows": [["D1", '6"', "Invented inlet"], ["D2", '4"', "Invented level (LT-99999)"]],
                           "box": [40, 40, 500, 300], "fully_visible": True})
        return {"items": out, "tables": tables}
