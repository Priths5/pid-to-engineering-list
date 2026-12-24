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

Run `run.bat` (or `run.sh`) once first; it installs the packages into `.venv`. Then, from this folder in PowerShell:

```powershell
.venv\Scripts\python.exe -m pid_extract demo samples/hp_separator_20VA301.pdf       # invented tags, free
.venv\Scripts\python.exe -m pid_extract estimate samples/hp_separator_20VA301.pdf   # tiles + cost estimate, free
.venv\Scripts\python.exe -m pid_extract run samples/hp_separator_20VA301.pdf --tiles "p1_r1_c2,p1_r2_c3"   # try 2 tiles
.venv\Scripts\python.exe -m pid_extract run samples/hp_separator_20VA301.pdf        # full run
.venv\Scripts\python.exe -m pid_extract spend                                       # total spent so far
```

On Mac or Linux, use `.venv/bin/python` instead of `.venv\Scripts\python.exe`.

Output goes to `runs/<drawing>/`: `run.json` (all rows with locations, for the review app),
`lists.xlsx`, and the rendered page image.

## How it works

```
PDF ─┬─ render page ─ overlapping tiles ─ Claude reads each tile ─┐
     │                                   (structured JSON answers) │
     └─ vector geometry (circles, squares) ─────────────┐          │
                                                        ▼          ▼
                     merge duplicates from tile overlaps, snap instruments onto exact bubbles
                                                        │
                     close-up pass: re-read low-confidence tags, and bubble- or valve-sized symbols nobody read
                                                        │
                     trace pipes along the line work: line numbers, From/To, connections (vector PDFs)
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
5. **Trace the pipes.** On vector PDFs, the drawn lines are joined into a network, across valves, reducers and
   crossings. Each line-number label is attached to its pipe, so valves, tie-ins and instruments get the line they sit on,
   and lines get From and To by following the flow arrows (`pid_extract/trace.py`). No model call is involved.
   Traced values are underlined with dots in the app; selecting the row lights up the pipe it followed. Where the drawing
   does not settle it (no number on the pipe, no arrow, several candidates) the cell stays blank and says why.
6. **Lists and checks.** Letters are decoded with ISA-5.1 (marked as derived), line numbers are
   split into size/fluid/area/sequence/class where the format allows, and rule checks flag issues:
   tags in the nozzle table missing from the drawing, controllers without transmitters, on-off
   valves without solenoids, actuated valves without fail positions, TBA values and more.

Nothing is tuned to the sample sheet: no tag numbers, coordinates or line-number format are
hard-coded.

## Cost control

- Every model response is cached on disk (`.cache/llm`), so re-running costs nothing.
- Tiles with nothing drawn on them are skipped without a call.
- Each run stops calling the model past `PID_MAX_RUN_USD` (default $3).
- `.cache/cost_ledger.jsonl` records every call; `.venv\Scripts\python.exe -m pid_extract spend` totals it.
- A full first pass on the sample sheet is about 20 tiles. The app estimates $0.90; the actual cost
  has been about half of that.

## The app

`pid_extract/server.py` (FastAPI) serves a plain HTML/JS front end from `pid_extract/static`; there is no
build step and nothing is loaded from the internet. It listens on this computer only, never sends the
key to the browser, and refuses requests from other web pages.

## Tests

```powershell
.venv\Scripts\python.exe -m pytest -q
```

On Mac or Linux: `.venv/bin/python -m pytest -q`.

`tests/test_app.py` covers the app: uploads, saved reviews, undo, export, unsafe paths, a refused key.
`tests/test_pipeline_fake.py` runs the whole pipeline on the sample with a fake model (no API
calls) and checks that locations survive tiling, merging and snapping.

`tests/test_trace.py` checks pipe tracing on small invented drawings.

## Tried on other drawings

Each run was compared with the drawing by eye (the DEXPI one also with its published data file). The drawings are not in
this repository.

| Drawing | Kind | Result |
|---|---|---|
| The sample sheet | vector | Tracing gave 44 of 78 valves a line number, both ends of 14 of 17 lines, and the line of 11 of 13 tie-ins. None was wrong. Most blanks are pipes with no number on the drawing. |
| [DEXPI C01](https://gitlab.com/dexpi/TrainingTestCases) (CC BY 4.0) | vector, German style, space-separated line numbers | All 12 lines, 5 equipment and 11 valves found. 1 of 3 tie-ins is wrong (a pipe-class mark read as a connector). |
| [LLNL PID-0301](https://www.osti.gov/servlets/purl/1357363), page 44 | scan | All 77 instrument tags (3 extra), 33 of 34 lines, 74 of 80 valves (2 extra), all 23 off-page connectors (1 extra). Interlock diamonds are only partly listed. |

## Limits (so far)

- Pipes are traced on vector PDFs only. On scans the line number of a valve is what the model reads beside it, so many
  stay blank.
- Hoses and other special items (such as `SP-` tags) have no list of their own.
- Interlock diamonds are often missed or read as something else on scans.
- Page rotation other than 0° is not handled.
- Letter descriptions are derived from ISA-5.1 and should be confirmed against the project legend.
