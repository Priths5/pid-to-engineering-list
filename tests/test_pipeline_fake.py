"""Runs the whole pipeline on the sample drawing with a fake model, so no API spend.
The fake 'sees' every bubble-sized vector circle and reports it with a sloppy box;
the test checks coordinates survive tiling, merging and snapping."""
import json
import random
import re
from pathlib import Path

from pid_extract.config import Settings
from pid_extract.llm import Spend
from pid_extract.pipeline import run
from pid_extract.vector import read_vectors

PDF = str(Path(__file__).parent.parent / "samples" / "hp_separator_20VA301.pdf")


class FakeLLM:
    def __init__(self, circles, drop_every=5):
        self.spend = Spend()
        self.circles = circles
        self.drop_every = drop_every
        self.tiles = {}

    def bind(self, tiles):
        self.tiles = {t.id: t for t in tiles}

    def call_tool(self, *, model, system, image_png, text, tool, max_tokens, tag):
        self.spend.calls += 1
        if tag.startswith("repair:"):
            return {"is_instrument": True, "letters": "XX", "number": "REPAIRED", "symbol": "circle",
                    "box": [0, 0, 10, 10], "confidence": 0.9}
        tid = re.search(r"tile (\S+) \(", text).group(1)
        t = self.tiles[tid]
        items, rng = [], random.Random(tid)
        for k, (cx, cy, size) in enumerate(self.circles):
            if k % self.drop_every == 0:  # the "model" misses some bubbles
                continue
            x0, y0, x1, y1 = t.box_pt
            if not (x0 + size / 2 < cx < x1 - size / 2 and y0 + size / 2 < cy < y1 - size / 2):
                continue
            jitter = lambda: rng.uniform(-0.25, 0.25) * size  # noqa: E731
            px = [(cx - size / 2 - x0 + jitter()) * t.scale, (cy - size / 2 - y0 + jitter()) * t.scale,
                  (cx + size / 2 - x0 + jitter()) * t.scale, (cy + size / 2 - y0 + jitter()) * t.scale]
            items.append({"kind": "instrument", "tag": f"PT-{k:05d}", "letters": "PT", "number": f"{k:05d}",
                          "symbol": "circle", "box": px, "fully_visible": True, "confidence": 0.9})
        return {"items": items, "tables": []}


def test_pipeline_end_to_end(tmp_path, monkeypatch):
    vec = read_vectors(PDF, 0)
    circles = [((s.box[0] + s.box[2]) / 2, (s.box[1] + s.box[3]) / 2, s.size)
               for s in vec.shapes if s.kind == "circle" and abs(s.size - 38.1) < 1]
    assert len(circles) >= 30

    fake = FakeLLM(circles)
    from pid_extract import pipeline, render
    real_make = render.make_tiles

    def make_and_bind(*a, **k):
        tiles = real_make(*a, **k)
        fake.bind(tiles)
        return tiles

    monkeypatch.setattr(pipeline.render, "make_tiles", make_and_bind)
    s = Settings()
    s.cache_dir = tmp_path / "cache"
    result = run(PDF, tmp_path / "out", fake, s, progress=lambda *_: None)

    inst = result["lists"]["instruments"]
    seen = [r for r in inst if r["tag"].startswith("PT-")]
    expected = [k for k in range(len(circles)) if k % fake.drop_every]
    assert len(seen) == len(expected), "every reported bubble should become exactly one row"
    for r in seen:
        k = int(r["tag"].split("-")[1])
        cx, cy, size = circles[k]
        occ = r["occurrences"][0]
        assert occ["located_by"] == "vector"
        b = occ["box"]
        assert abs((b[0] + b[2]) / 2 - cx) < 1 and abs((b[1] + b[3]) / 2 - cy) < 1, r["tag"]

    repaired = [r for r in inst if r["tag"] == "XX-REPAIRED"]
    assert repaired, "missed bubbles should be found by the close-up pass"
    assert (tmp_path / "out" / "lists.xlsx").exists()
    assert json.loads((tmp_path / "out" / "run.json").read_text())["meta"]["source"].endswith(".pdf")
