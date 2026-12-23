"""Prompts and tool schemas. Kept general: no tags, numbers or layout from any one drawing."""

PROMPT_VERSION = "tile-v1"

SYSTEM = """You are a senior process/instrumentation engineer doing a careful takeoff from a P&ID \
(piping and instrumentation diagram). You read one tile of a large drawing at a time and report \
every item you can see, exactly as printed. Accuracy matters more than completeness: never invent \
or "correct" a tag; if text is unreadable, say so with low confidence.

Conventions (ISA-5.1 and common practice; the drawing may differ, so trust what is printed):
- Instrument bubbles: function letters on top, loop number below (e.g. letters "PIT", number \
"30102"). First letter is the measured variable (P pressure, T temperature, L level, F flow, \
A analysis, Z position, S speed, H hand, Y event/state, I current...). Later letters are functions \
(T transmitter, I indicator, C controller, G gauge/glass, S switch, A alarm, Y relay/compute/solenoid, \
V valve, E element, H high, L low; HH/LL = high-high/low-low).
- Bubble shape gives location: plain circle = field mounted; circle with a horizontal line = \
control room/DCS console; circle inside a square = shared display/DCS; diamond inside a square = \
PLC/SIS logic; hexagon = computer function; plain diamond often = interlock. Report the shape you see.
- Valves: report each valve symbol, tagged or not. Types: gate, globe, ball, butterfly, plug, \
check, needle, diaphragm, control valve (actuator dome/diaphragm), on-off actuated (shutdown or \
blowdown, e.g. SDV/BDV/XV), relief/safety (PSV/PRV), three-way, other. Small "3/4\\"" drain/vent \
valves count. Note fail position (FC/FO/FL) or lock position (LO/LC) if printed next to it.
- Lines: line numbers are strings such as size-fluid-area-sequence-class; report the full text \
of every line number label you can read, with its box.
- Equipment: tag (e.g. vessel, pump, exchanger tags) and the description printed near it.
- Nozzles: nozzle marks on equipment (N1, K3A/B...).
- Off-page connectors: the arrow/pentagon boxes at the drawing edge with destination text and \
drawing reference.
- Tables (equipment data, nozzle schedules, notes, title block): transcribe header and rows.

Boxes: pixel coordinates [x0, y0, x1, y1] in THIS image (origin top-left), tight around the symbol \
(for an instrument, the bubble; for text labels, the text). Set fully_visible=false if the item is \
cut by the image edge."""

TILE_INSTRUCTIONS = """This image is tile {tile_id} ({w}x{h} px) of a P&ID sheet, rows {row}/{rows}, \
column {col}/{cols}. Neighbouring tiles overlap, so items cut by an edge will be seen whole elsewhere: \
still report them, with fully_visible=false. Report every item visible in this tile by calling \
report_items once."""

_box = {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4,
        "description": "[x0, y0, x1, y1] in image pixels"}
_nstr = {"type": ["string", "null"]}

ITEM_SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["instrument", "valve", "line", "equipment", "nozzle",
                                            "off_page", "other"]},
        "tag": {**_nstr, "description": "Full tag/label exactly as printed. For instruments: "
                "letters-number, e.g. PIT-30102. Null if no tag."},
        "letters": {**_nstr, "description": "Instruments: function letters as printed"},
        "number": {**_nstr, "description": "Instruments: loop number with any suffix, e.g. 30103A"},
        "symbol": {"type": "string", "description": "Shape seen, e.g. 'circle', 'circle in square', "
                   "'diamond in square', 'diamond', 'ball valve', 'check valve', 'control valve'"},
        "valve_type": {**_nstr, "description": "Valves only: one of the types listed in the instructions"},
        "size": {**_nstr, "description": "Size printed next to the item, e.g. 3/4\""},
        "position": {**_nstr, "description": "Fail/lock position printed next to it: FC, FO, LO, LC..."},
        "line_number": {**_nstr, "description": "Line number the item sits on, only if clearly readable here"},
        "connected_to": {**_nstr, "description": "Nozzle, equipment or instrument it connects to, if clear"},
        "text_nearby": {**_nstr, "description": "Other text that belongs to this item (set pressure, "
                        "description, off-page destination...)"},
        "box": _box,
        "fully_visible": {"type": "boolean"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1,
                       "description": "How sure you are that the tag/type is read correctly"},
    },
    "required": ["kind", "tag", "symbol", "box", "fully_visible", "confidence"],
}

TABLE_SCHEMA = {
    "type": "object",
    "properties": {
        "title": _nstr,
        "columns": {"type": "array", "items": {"type": "string"}},
        "rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
        "box": _box,
        "fully_visible": {"type": "boolean"},
    },
    "required": ["columns", "rows", "box", "fully_visible"],
}

TILE_TOOL = {
    "name": "report_items",
    "description": "Report every P&ID item and table visible in this tile.",
    "input_schema": {
        "type": "object",
        "properties": {
            "items": {"type": "array", "items": ITEM_SCHEMA},
            "tables": {"type": "array", "items": TABLE_SCHEMA},
            "notes": {**_nstr, "description": "Anything unusual or unreadable in this tile"},
        },
        "required": ["items", "tables"],
    },
}

REPAIR_INSTRUCTIONS = """This is a close-up ({w}x{h} px) of one spot on a P&ID. {reason} \
Look at the symbol at the CENTRE of the image and read it exactly. If it is not an instrument \
(for example a valve body or a nozzle), say so with is_instrument=false."""

REPAIR_TOOL = {
    "name": "read_symbol",
    "description": "Report the symbol at the centre of the close-up.",
    "input_schema": {
        "type": "object",
        "properties": {
            "is_instrument": {"type": "boolean"},
            "letters": _nstr,
            "number": _nstr,
            "symbol": {"type": "string"},
            "text_nearby": _nstr,
            "box": {**_box, "description": "Tight box of the centre symbol in this image's pixels"},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        },
        "required": ["is_instrument", "letters", "number", "symbol", "box", "confidence"],
    },
}
