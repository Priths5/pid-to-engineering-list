"""Stage 3: a second, closer look.

1. Learn this sheet's bubble size from the instruments that snapped to vector circles.
2. Any bubble-sized circle or square that no instrument covers is a likely miss.
3. Low-confidence or incomplete instrument reads are also re-checked.
Each suspect spot is rendered at high resolution and read again on its own."""
from __future__ import annotations

import io
import logging
import statistics
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import pypdfium2 as pdfium

from .geometry import Box, center, contains_point, expand
from .llm import LLM, BudgetExceeded
from .merge import Item, norm_tag
from .prompts import REPAIR_INSTRUCTIONS, REPAIR_TOOL, SYSTEM
from .render import render_region
from .vector import Shape

log = logging.getLogger(__name__)


@dataclass
class Suspect:
    page: int
    box: Box               # the symbol (page points)
    reason: str
    item: Item | None = None


def bubble_size(items: list[Item]) -> float | None:
    sizes = [it.fields["bubble_size"] for it in items if it.kind == "instrument" and it.fields.get("bubble_size")]
    return statistics.median(sizes) if len(sizes) >= 3 else None


def find_suspects(items: list[Item], shapes_by_page: dict[int, list[Shape]], low_conf: float = 0.6) -> list[Suspect]:
    suspects: list[Suspect] = []
    size = bubble_size(items)
    if size:
        for page, shapes in shapes_by_page.items():
            covered = [it.box for it in items if it.page == page and it.kind == "instrument"]
            others = [expand(it.box, 1.1) for it in items if it.page == page and it.kind != "instrument"]
            seen: list[tuple[float, float]] = []
            for s in shapes:
                if not (0.88 <= s.size / size <= 1.12):
                    continue
                cx, cy = center(s.box)
                if any(contains_point(b, cx, cy) for b in covered) or any(contains_point(b, cx, cy) for b in others):
                    continue
                if any(abs(cx - x) < size / 2 and abs(cy - y) < size / 2 for x, y in seen):
                    continue
                seen.append((cx, cy))
                suspects.append(Suspect(page, s.box, "A bubble-shaped symbol here was not read in the first pass."))
    for it in items:
        if it.kind != "instrument":
            continue
        missing = not (it.fields.get("letters") and it.fields.get("number"))
        if missing or it.confidence < low_conf or any(f.startswith("tiles disagree") for f in it.flags):
            suspects.append(Suspect(it.page, it.box, f"The first read was '{it.tag or 'unreadable'}' "
                                    "and needs confirming.", it))
    return suspects


def _png(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def run_repairs(llm: LLM, model: str, pdf_path: str, items: list[Item], suspects: list[Suspect],
                dpi: int, limit: int, workers: int = 4) -> list[Item]:
    """Returns new items for misses; updates existing items in place."""
    suspects = suspects[:limit]
    doc = pdfium.PdfDocument(pdf_path)
    jobs = []
    for s in suspects:
        region = expand(s.box, 3.2)
        img = render_region(doc, s.page, region, dpi)
        jobs.append((s, region, img))
    doc.close()

    def work(job):
        s, region, img = job
        text = REPAIR_INSTRUCTIONS.format(w=img.width, h=img.height, reason=s.reason)
        return llm.call_tool(model=model, system=SYSTEM, image_png=_png(img), text=text, tool=REPAIR_TOOL,
                             max_tokens=800, tag=f"repair:p{s.page + 1}:{int(s.box[0])},{int(s.box[1])}")

    new_items: list[Item] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [(job, pool.submit(work, job)) for job in jobs]
        for (s, region, img), fut in futures:
            try:
                r = fut.result()
            except BudgetExceeded:
                break
            except Exception:
                log.exception("repair failed")
                continue
            letters, number = r.get("letters"), r.get("number")
            if s.item is not None:
                it = s.item
                if not r.get("is_instrument"):
                    it.flags.append("close-up says this may not be an instrument")
                    it.confidence = min(it.confidence, 0.3)
                elif letters and number:
                    new_tag = norm_tag(f"{letters}-{number}")
                    if new_tag != it.tag:
                        it.flags.append(f"close-up read {new_tag} (first pass: {it.tag})")
                    it.tag = new_tag
                    it.fields.update(letters=letters, number=number)
                    it.confidence = max(it.confidence, float(r.get("confidence", 0.5)))
                    it.flags.append("confirmed by close-up")
                continue
            if r.get("is_instrument") and letters and number and float(r.get("confidence", 0)) >= 0.4:
                new_items.append(Item(
                    id="", kind="instrument", tag=norm_tag(f"{letters}-{number}"), page=s.page, box=s.box,
                    confidence=float(r.get("confidence", 0.5)),
                    fields={"letters": letters, "number": number, "symbol": r.get("symbol"),
                            "text_nearby": r.get("text_nearby")},
                    sources=["close-up"], located_by="vector", flags=["missed in first pass, found by close-up"]))
    return new_items
