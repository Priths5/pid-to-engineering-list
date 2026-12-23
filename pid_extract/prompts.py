"""Prompts and tool schemas. Kept general: no tags, numbers or layout from any one drawing."""

PROMPT_VERSION = "tile-v3"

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
blowdown, e.g. SDV/BDV/XV), relief/safety (PSV/PRV), three-way, other. Common manual symbols: \
bow-tie = gate; bow-tie with a filled centre dot = globe; bow-tie with an open centre circle, or an open \
circle between bars or flange lines, = ball; a legend on the drawing overrides this. Valves often have no \
tag, only a size (or TBA) beside them: follow every pipe through the tile and report each symbol sitting \
on it, large or small. Drain/vent valves count: give their type from the symbol and mention drain or vent in \
text_nearby. When a valve is drawn right at a nozzle, report two items: the nozzle (with its mark as the tag) and the valve. \
Give a size only to the symbol it is printed beside, never to its neighbour. Note fail position (FC/FO/FL) or lock position (LO/LC) if printed next to it.
- Lines: line numbers are strings such as size-fluid-area-sequence-class; report the full text \
of every line number label you can read in tag, with its box. If other linework covers a character, \
do not guess it from other labels: report what is legible and lower the confidence.
- Equipment: tag (e.g. vessel, pump, exchanger tags) and the description printed near it.
- Text cut by the image edge: report only the characters you can see and set fully_visible=false. \
Never complete it from another tag.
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
        "tag": {**_nstr, "description": "Full tag/label exactly as printed, including line numbers. For instruments: "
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

VALVE_REPAIR_INSTRUCTIONS = """This is a close-up ({w}x{h} px) of one spot on a P&ID. {reason} \
Look at the symbol at the CENTRE of the image. If it is a valve, report its type and any tag, size and \
position printed beside it (null when there is none). If it is anything else (a letter, a bubble, a \
fitting, a nozzle flange), say so with is_valve=false."""

VALVE_REPAIR_TOOL = {
    "name": "read_valve",
    "description": "Report the valve at the centre of the close-up, or say that it is not a valve.",
    "input_schema": {
        "type": "object",
        "properties": {
            "is_valve": {"type": "boolean"},
            "tag": {**_nstr, "description": "Valve tag as printed, null if none. A size or TBA is not a tag."},
            "symbol": {"type": "string"},
            "valve_type": _nstr,
            "size": {**_nstr, "description": "Size printed beside this valve, e.g. 3/4\""},
            "position": {**_nstr, "description": "FC, FO, LO, LC... if printed beside it"},
            "text_nearby": _nstr,
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        },
        "required": ["is_valve", "tag", "symbol", "valve_type", "size", "position", "confidence"],
    },
}
