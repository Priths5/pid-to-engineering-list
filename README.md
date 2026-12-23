# P&ID to engineering lists

Turns a P&ID (piping and instrumentation diagram) PDF into engineering lists (instruments,
valves, lines, equipment, nozzles, tie-ins). Every row records where on the drawing it came from,
so an engineer can check it in seconds.

## Start

Windows (PowerShell):

```powershell
.\run.bat
```

Mac or Linux:

```bash
sh run.sh
```

This needs Python 3.10 or newer. The first start sets everything up, then the app opens in your
browser at http://127.0.0.1:8000. Put your key and gateway address in `.env` (created for you, never
commit it); the app picks them up without a restart. If `ANTHROPIC_BASE_URL` is already set in the
terminal, it wins over `.env`.

No key yet? Upload a drawing and choose **Try with made-up data**: the whole app works, with invented
tags, for free. Those runs are labelled as demo data on screen and in the Excel file.

## Reviewing

1. Drop a P&ID on the first screen. You see the cost before anything is sent.
2. Click a row to jump to it on the drawing, or click a highlight to find its row. A close-up of the
   symbol sits beside the row's details.
3. Accept (`A`), reject (`R`) or edit (`E`, or double-click a cell). `U` undoes. `N` adds a row the
   model missed: draw a box around it. `?` lists all keys.
4. **Checks** lists possible mistakes on the drawing. It is worked out again after every correction.
5. **Export to Excel** includes the status, what the model read before your edits, and where each row is on
   the sheet. Rejected rows go to a sheet of their own.

Reviews are saved at once to `review.json` beside the untouched model output (`run.json`).

## The assistant

**Assistant** in the review screen opens a chat about the drawing. Ask a question, or press **Check this drawing
for mistakes**. It gets your corrected lists, the rule checks and a picture of the sheet, and zooms in on the
drawing before it answers (`pid_extract/chat.py`).

- It never changes a row. Corrections arrive as suggestions with an Apply button, possible drawing problems with
  an Add to checks button. It can only suggest changing a row after viewing that spot close up.
- Row links in answers are checked against the run, so a made-up row id is never shown as a link.
- Nothing is sent until you press Send or the check button. Each answer shows its cost. One question stops at about
  $0.25, and all questions about one drawing at about `PID_MAX_CHAT_USD` (default $0.50).
- The conversation is kept in `chat.json` beside the run. On demo runs the replies are canned and free.

## Command line

```bash
python -m pid_extract demo samples/hp_separator_20VA301.pdf       # invented tags, free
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
                     close-up pass: re-read low-confidence tags, and bubble- or valve-sized symbols nobody read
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

## The app

`pid_extract/server.py` (FastAPI) serves a plain HTML/JS front end from `pid_extract/static`; there is no
build step and nothing is loaded from the internet. It listens on this computer only, never sends the
key to the browser, and refuses requests from other web pages.

## Tests

```bash
pytest -q
```

`tests/test_app.py` covers the app: uploads, saved reviews, undo, export, unsafe paths, a refused key.
`tests/test_pipeline_fake.py` runs the whole pipeline on the sample with a fake model (no API
calls) and checks that locations survive tiling, merging and snapping.

## Limits (so far)

- Untagged items are associated with lines only if the model reads the line label nearby;
  geometric line tracing is not done yet.
- Page rotation other than 0° is not handled.
- Letter descriptions are derived from ISA-5.1 and should be confirmed against the project legend.
