"""Render PDF pages to images and cut them into overlapping tiles."""
from __future__ import annotations

import io
from dataclasses import dataclass

import pypdfium2 as pdfium
from PIL import Image

from .geometry import Box

Image.MAX_IMAGE_PIXELS = None


@dataclass
class Tile:
    page: int
    index: int
    row: int
    col: int
    box_pt: Box          # tile extent on the page, in points
    scale: float         # pixels per point
    image: Image.Image

    @property
    def id(self) -> str:
        return f"p{self.page + 1}_r{self.row}_c{self.col}"

    def png_bytes(self) -> bytes:
        buf = io.BytesIO()
        self.image.save(buf, format="PNG", optimize=True)
        return buf.getvalue()

    def to_page(self, box_px: list[float]) -> Box:
        """Convert a box in tile pixels to page points (clamped to the tile)."""
        w, h = self.image.size
        x0, y0, x1, y1 = (float(v) for v in box_px)
        x0, x1 = sorted((min(max(x0, 0), w), min(max(x1, 0), w)))
        y0, y1 = sorted((min(max(y0, 0), h), min(max(y1, 0), h)))
        ox, oy = self.box_pt[0], self.box_pt[1]
        return (ox + x0 / self.scale, oy + y0 / self.scale, ox + x1 / self.scale, oy + y1 / self.scale)


def open_pdf(path: str) -> pdfium.PdfDocument:
    return pdfium.PdfDocument(path)


def page_size(doc: pdfium.PdfDocument, page: int) -> tuple[float, float]:
    return doc[page].get_size()


def render_page(doc: pdfium.PdfDocument, page: int, dpi: int) -> Image.Image:
    return doc[page].render(scale=dpi / 72, grayscale=True).to_pil().convert("L")


def render_region(doc: pdfium.PdfDocument, page: int, box: Box, dpi: int) -> Image.Image:
    """Render only part of a page (box in top-left points) at the given dpi."""
    pg = doc[page]
    w, h = pg.get_size()
    x0, y0 = max(0.0, box[0]), max(0.0, box[1])
    x1, y1 = min(w, box[2]), min(h, box[3])
    # pdfium crop is (left, bottom, right, top) amounts removed, bottom-left origin
    crop = (x0, h - y1, w - x1, y0)
    return pg.render(scale=dpi / 72, crop=crop, grayscale=True).to_pil().convert("L")


def _starts(total: int, size: int, overlap: int) -> list[int]:
    if total <= size:
        return [0]
    stride = size - overlap
    starts = list(range(0, total - size, stride))
    starts.append(total - size)  # last tile flush with the edge
    return starts


def make_tiles(doc: pdfium.PdfDocument, page: int, dpi: int, tile_px: int, overlap_px: int) -> list[Tile]:
    img = render_page(doc, page, dpi)
    scale = dpi / 72
    W, H = img.size
    tiles: list[Tile] = []
    for r, y in enumerate(_starts(H, tile_px, overlap_px)):
        for c, x in enumerate(_starts(W, tile_px, overlap_px)):
            crop = img.crop((x, y, min(x + tile_px, W), min(y + tile_px, H)))
            box_pt = (x / scale, y / scale, (x + crop.width) / scale, (y + crop.height) / scale)
            tiles.append(Tile(page, len(tiles), r, c, box_pt, scale, crop))
    return tiles


def image_tokens(img: Image.Image) -> int:
    """Approximate Claude image token count."""
    return int(img.width * img.height / 750) + 1
