"""Read exact symbol outlines from a vector PDF.

Many P&IDs are exported from CAD as vector PDFs. Their circles and squares give exact
positions for instrument bubbles, which we use to (a) snap the model's approximate
boxes onto the real symbol and (b) find bubbles the model missed. Nothing here is
specific to one drawing: sizes are learned per sheet from what the model found.
Scanned PDFs simply yield no shapes and the pipeline falls back to model boxes.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

import pdfplumber

from .geometry import Box


@dataclass
class Shape:
    kind: str          # "circle" | "square"
    box: Box

    @property
    def size(self) -> float:
        return (self.box[2] - self.box[0] + self.box[3] - self.box[1]) / 2


@dataclass
class PageVectors:
    page: int
    width: float
    height: float
    shapes: list[Shape]
    n_text_chars: int
    n_images: int

    @property
    def is_vector(self) -> bool:
        return len(self.shapes) > 0


def _squareish(w: float, h: float, tol: float = 0.08) -> bool:
    return w > 0 and h > 0 and abs(w - h) / max(w, h) <= tol


def read_vectors(pdf_path: str, page: int) -> PageVectors:
    with pdfplumber.open(pdf_path) as pdf:
        p = pdf.pages[page]
        short = min(p.width, p.height)
        min_size = short * 0.004   # ignore text glyphs and tiny marks
        max_size = short * 0.06    # ignore large frames and tables
        shapes: list[Shape] = []
        for c in p.curves:
            w, h = c["x1"] - c["x0"], c["bottom"] - c["top"]
            if min_size <= w <= max_size and _squareish(w, h) and len(c.get("pts", [])) >= 8:
                shapes.append(Shape("circle", (c["x0"], c["top"], c["x1"], c["bottom"])))
        for r in p.rects:
            w, h = r["width"], r["height"]
            if min_size <= w <= max_size and _squareish(w, h, 0.03):
                shapes.append(Shape("square", (r["x0"], r["top"], r["x1"], r["bottom"])))
        return PageVectors(page, p.width, p.height, _dedupe(shapes), len(p.chars), len(p.images))


def _dedupe(shapes: list[Shape]) -> list[Shape]:
    seen, out = set(), []
    for s in shapes:
        key = (s.kind,) + tuple(round(v, 1) for v in s.box)
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out


def size_histogram(shapes: list[Shape]) -> Counter:
    return Counter((s.kind, round(s.size, 1)) for s in shapes)
