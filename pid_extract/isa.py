"""Decode instrument function letters (ISA-5.1). The description is derived, so the
review screen marks it as 'derived' for the engineer to confirm."""
from __future__ import annotations

import re

FIRST = {
    "A": "Analysis", "B": "Burner/combustion", "C": "User-defined", "D": "User-defined",
    "E": "Voltage", "F": "Flow", "G": "User-defined", "H": "Hand", "I": "Current",
    "J": "Power", "K": "Time", "L": "Level", "M": "User-defined", "N": "User-defined",
    "O": "User-defined", "P": "Pressure", "Q": "Quantity", "R": "Radiation", "S": "Speed",
    "T": "Temperature", "U": "Multivariable", "V": "Vibration", "W": "Weight", "X": "Unclassified",
    "Y": "Event/state", "Z": "Position",
}
MODIFIER = {"D": "differential", "F": "ratio", "J": "scan", "K": "rate of change", "Q": "totalize"}
FUNCTION = {
    "A": "alarm", "B": "user-defined", "C": "controller", "E": "element", "G": "gauge/glass",
    "I": "indicator", "K": "control station", "L": "light", "O": "orifice/restriction",
    "P": "test point", "R": "recorder", "S": "switch", "T": "transmitter", "U": "multifunction",
    "V": "valve", "W": "well", "X": "unclassified", "Y": "relay/compute/solenoid", "Z": "actuator/driver",
}
LEVELS = {"HH": "high-high", "LL": "low-low", "H": "high", "L": "low", "M": "middle"}

# Common whole-tag meanings that letter-by-letter decoding gets wrong
SPECIAL = {
    "PSV": "Pressure safety valve", "PRV": "Pressure relief valve", "PSE": "Pressure safety element (rupture disc)",
    "TSV": "Thermal safety valve", "LG": "Level gauge (glass)", "PG": "Pressure gauge", "TG": "Temperature gauge",
    "SDV": "Shutdown valve", "BDV": "Blowdown valve", "ESDV": "Emergency shutdown valve", "XV": "On-off valve",
    "SV": "Solenoid or safety valve",
    "HV": "Hand-operated valve", "SY": "Solenoid valve", "I": "Interlock",
}
VALVE_PREFIXES = {"PSV", "PRV", "TSV", "SDV", "BDV", "ESDV", "XV", "HV", "PCV", "LCV", "FCV", "TCV",
                  "PV", "LV", "FV", "TV", "HCV"}

TAG_RE = re.compile(r"^\s*([A-Z]{1,6})[\s\-_]*([0-9][0-9A-Z./\-]*)\s*$")


def split_tag(tag: str | None) -> tuple[str | None, str | None]:
    if not tag:
        return None, None
    m = TAG_RE.match(tag.upper())
    return (m.group(1), m.group(2)) if m else (None, None)


def loop_number(number: str | None) -> str | None:
    """30103A -> 30103, 4750.03 -> 4750.03, 0301-06 -> 0301-06"""
    m = re.match(r"\d+(?:[.-]\d+)*", number or "")
    return m.group(0) if m else number


def describe(letters: str | None) -> str | None:
    if not letters:
        return None
    L = letters.upper()
    if L in SPECIAL:
        return SPECIAL[L]
    first = FIRST.get(L[0])
    if not first:
        return None
    rest, words = L[1:], [first]
    if rest and rest[0] in MODIFIER and len(rest) > 1:
        words.append(MODIFIER[rest[0]])
        rest = rest[1:]
    elif rest[:1] == "S" and rest[1:2] in ("V", "E"):  # PSV / PSE style safety devices
        words.append("safety")
        rest = rest[1:]
    level = ""
    for lv in ("HH", "LL"):
        if rest.endswith(lv):
            level, rest = LEVELS[lv], rest[: -len(lv)]
            break
    else:
        if len(rest) > 1 and rest[-1] in "HL" and rest[-2] in "ASY":
            level, rest = LEVELS[rest[-1]], rest[:-1]
    funcs = [FUNCTION.get(ch, f"'{ch}'") for ch in rest]
    text = " ".join(words + funcs)
    if level:
        text += f" ({level})"
    return text[0].upper() + text[1:]


# Devices whose first letter does not name something being measured (S in SDV is "shutdown", not speed)
NO_VARIABLE = {"SDV", "BDV", "ESDV", "XV", "SV", "SY", "I"}


def variable(letters: str | None) -> str | None:
    if letters and letters.upper() in NO_VARIABLE:
        return None
    return FIRST.get(letters[0].upper()) if letters else None


def is_valve_tag(letters: str | None) -> bool:
    return bool(letters) and (letters.upper() in VALVE_PREFIXES or letters.upper().endswith("V"))


def location_from_symbol(symbol: str | None) -> str:
    s = (symbol or "").lower()
    if "hexagon" in s:
        return "Computer function"
    if "diamond" in s and "square" in s:
        return "PLC / SIS logic"
    oval = "oval" in s or "rounded" in s  # ISO style bubbles
    if "square" in s or ("shared" in s and not oval):
        return "DCS shared display"
    bubble = oval or "circle" in s or "bubble" in s
    if bubble and ("line" in s or "panel" in s):
        return "Control room"
    if "diamond" in s:
        return "Interlock / logic"
    if bubble:
        return "Field"
    return "Unknown"
