"""Stage 3: a second, closer look.

1. Learn this sheet's bubble size from the instruments that snapped to vector circles.
2. Any bubble-sized circle or square that no instrument covers is a likely miss.
3. Low-confidence or incomplete instrument reads are also re-checked.
4. Valves drawn with a circle get the same treatment: sizes are learned from the valves that were
   read, and any uncovered circle of such a size is looked at again.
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
from .prompts import REPAIR_INSTRUCTIONS, REPAIR_TOOL, SYSTEM, VALVE_REPAIR_INSTRUCTIONS, VALVE_REPAIR_TOOL
from .render import render_region
from .vector import Shape

log = logging.getLogger(__name__)


@dataclass
class Suspect:
    page: int
    box: Box               # the symbol (page points)
    reason: str
    item: Item | None = None
    kind: str = "instrument"


def bubble_size(items: list[Item]) -> float | None:
    sizes = [it.fields["bubble_size"] for it in items if it.kind == "instrument" and it.fields.get("bubble_size")]
    return statistics.median(sizes) if len(sizes) >= 3 else None


def find_suspects(items: list[Item], shapes_by_page: dict[int, list[Shape]],
                  read_areas: dict[int, list[Box]] | None = None, low_conf: float = 0.6) -> list[Suspect]:
    """read_areas limits the search for misses to the tiles that were read (default: whole pages)."""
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
                if read_areas is not None and not _inside(s.box, read_areas.get(page, [])):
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


def _inside(box: Box, areas: list[Box]) -> bool:
    return any(a[0] <= box[0] and a[1] <= box[1] and box[2] <= a[2] and box[3] <= a[3] for a in areas)


def find_valve_suspects(items: list[Item], shapes_by_page: dict[int, list[Shape]],
                        read_areas: dict[int, list[Box]] | None = None, tol: float = 0.04) -> list[Suspect]:
    suspects: list[Suspect] = []
    for page, shapes in shapes_by_page.items():
        circles = [s for s in shapes if s.kind == "circle"]
        valves = [it.box for it in items if it.page == page and it.kind == "valve"]
        bubbles = [it.box for it in items if it.page == page and it.kind == "instrument"]
        in_valves = [s.size for s in circles if any(contains_point(b, *center(s.box)) for b in valves)
                     and not any(contains_point(b, *center(s.box)) for b in bubbles)]
        sizes = [a for a in in_valves if sum(abs(a - b) <= tol * a for b in in_valves) >= 2]
        for s in circles:
            if not any(abs(s.size - a) <= tol * a for a in sizes):
                continue
            if any(contains_point(b, *center(s.box)) for b in valves + bubbles):
                continue
            if read_areas is not None and not _inside(s.box, read_areas.get(page, [])):
                continue
            if any(contains_point(o.box, *center(s.box)) for o in suspects if o.page == page):
                continue
            twins = sum(abs(s.size - a) <= tol * a for a in in_valves)
            suspects.append(Suspect(page, s.box, f"This circle was not read in the first pass. {twins} circles of the "
                                    "same size on this sheet were read as valves, some with the pipe drawn through "
                                    "the circle.", kind="valve"))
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
        region = expand(s.box, 5 if s.kind == "valve" else 3.2)  # valve sizes are printed beside the symbol
        img = render_region(doc, s.page, region, dpi)
        jobs.append((s, region, img))
    doc.close()

    def work(job):
        s, region, img = job
        words, tool = ((VALVE_REPAIR_INSTRUCTIONS, VALVE_REPAIR_TOOL) if s.kind == "valve"
                       else (REPAIR_INSTRUCTIONS, REPAIR_TOOL))
        text = words.format(w=img.width, h=img.height, reason=s.reason)
        return llm.call_tool(model=model, system=SYSTEM, image_png=_png(img), text=text, tool=tool,
                             max_tokens=3000, tag=f"repair:p{s.page + 1}:{int(s.box[0])},{int(s.box[1])}")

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
            if s.kind == "valve":
                if r.get("is_valve") and float(r.get("confidence", 0)) >= 0.4:
                    new_items.append(Item(
                        id="", kind="valve", tag=norm_tag(r.get("tag")), page=s.page, box=expand(s.box, 1.3),
                        confidence=float(r.get("confidence", 0.5)),
                        fields={k: r.get(k) for k in ("symbol", "valve_type", "size", "position", "text_nearby")},
                        sources=["close-up"], located_by="vector",
                        flags=["missed in first pass, found by close-up"]))
                continue
            letters, number = r.get("letters"), r.get("number")
            if s.item is not None:
                it = s.item
                if not r.get("is_instrument"):
                    it.flags.append("close-up says this may not be an instrument")
                    it.confidence = min(it.confidence, 0.3)
                elif letters and number and ".." not in f"{letters}{number}":  # dots stand for characters it could not see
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
