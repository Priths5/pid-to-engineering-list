# P&ID to engineering lists

Turns a P&ID (piping and instrumentation diagram) PDF into engineering lists (instruments,
valves, lines, equipment, nozzles, tie-ins). Every row records where on the drawing it came from,
so an engineer can check it in seconds.

> Status: extractor pipeline (this commit). Review interface comes next.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then put your key and gateway address in .env (never commit it)

python -m pid_extract estimate samples/hp_separator_20VA301.pdf   # tiles + cost estimate, free
python -m pid_extract run samples/hp_separator_20VA301.pdf --tiles p1_r1_c2,p1_r2_c3   # try 2 tiles
python -m pid_extract run samples/hp_separator_20VA301.pdf        # full run
python -m pid_extract spend                                       # total spent so far
```

Output goes to `runs/<drawing>/`: `run.json` (all rows with locations, for the review app),
`lists.xlsx`, and the rendered page image.

## How it works

```
PDF ─┬─ render page ─ overlapping tiles ─ Claude reads each tile ─┐
     │                                   (forced tool call, JSON)  │
     └─ vector geometry (circles, squares) ─────────────┐          │
                                                        ▼          ▼
                     merge duplicates from tile overlaps, snap instruments onto exact bubbles
                                                        │
                     close-up pass: re-read low-confidence tags and bubble-shaped symbols nobody read
                                                        │
                     build lists (ISA-5.1 letter decoding, line-number parsing) ─ rule checks ─ JSON + Excel
```

1. **Render and tile.** Each page is rendered at 200 dpi and cut into 1568 px tiles with overlap,
   so small tags stay legible without the model downscaling the image.
2. **Read tiles.** Claude returns every instrument, valve, line number, equipment tag, nozzle,
   off-page connector and table as structured JSON with a pixel box (`pid_extract/prompts.py`).
3. **Locate exactly.** Boxes are converted to page coordinates. If the PDF is vector (most CAD
   exports), each instrument snaps onto its real bubble outline, so highlights are exact. Scanned
   PDFs fall back to the model's box.
4. **Second look.** The pipeline learns this sheet's bubble size from what it found, then
   re-reads, at 300 dpi, every bubble no row covers and every low-confidence or disputed tag.
5. **Lists and checks.** Letters are decoded with ISA-5.1 (marked as derived), line numbers are
   split into size/fluid/area/sequence/class where the format allows, and rule checks flag issues:
   tags in the nozzle table missing from the drawing, controllers without transmitters, on-off
   valves without solenoids, actuated valves without fail positions, TBA values and more.

Nothing is tuned to the sample sheet: no tag numbers, coordinates or line-number format are
hard-coded.

## Cost control

- Every model response is cached on disk (`.cache/llm`), so re-running costs nothing.
- Each run stops calling the model past `PID_MAX_RUN_USD` (default $3).
- `.cache/cost_ledger.jsonl` records every call; `python -m pid_extract spend` totals it.
- A full first pass on the sample sheet is about 20 tiles, roughly $0.90 with Sonnet 5.5.

## Tests

```bash
pytest -q
```

`tests/test_pipeline_fake.py` runs the whole pipeline on the sample with a fake model (no API
calls) and checks that locations survive tiling, merging and snapping.

## Limits (so far)

- Untagged items are associated with lines only if the model reads the line label nearby;
  geometric line tracing is not done yet.
- Page rotation other than 0° is not handled.
- Letter descriptions are derived from ISA-5.1 and should be confirmed against the project legend.
