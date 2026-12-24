from pid_extract import isa
from pid_extract.lists import parse_line_number
from pid_extract.merge import norm_tag


def test_isa_descriptions():
    assert isa.describe("PIT") == "Pressure indicator transmitter"
    assert isa.describe("PSHH") == "Pressure switch (high-high)"
    assert isa.describe("LAHH") == "Level alarm (high-high)"
    assert isa.describe("TSH") == "Temperature switch (high)"
    assert isa.describe("PSV") == "Pressure safety valve"
    assert isa.describe("PDIT") == "Pressure differential indicator transmitter"
    assert isa.describe("LIC") == "Level indicator controller"
    assert isa.describe("ZSL") == "Position switch (low)"
    assert isa.describe("9X") is None
    assert isa.variable("SDV") is None and isa.variable("ST") == "Speed"


def test_split_tag():
    assert isa.split_tag("PIT-30102") == ("PIT", "30102")
    assert isa.split_tag("PSV 30103A") == ("PSV", "30103A")
    assert isa.split_tag("hello world") == (None, None)


def test_line_numbers():
    p = parse_line_number('28"-PT-20-30101-BC01')
    assert (p["size"], p["fluid"], p["area"], p["sequence"], p["pipe_class"]) == ('28"', "PT", "20", "30101", "BC01")
    p = parse_line_number("TBA-VF-20-30106-AC01")
    assert p["size"] == "TBA" and p["sequence"] == "30106"
    p = parse_line_number('6"-P-1001-A1A')
    assert p["fluid"] == "P" and p["sequence"] == "1001" and p["pipe_class"] == "A1A"
    assert not parse_line_number("XYZ")["parsed"]


def test_norm_tag():
    assert norm_tag(" pit - 30102 ") == "PIT-30102"
    assert norm_tag('3/4″-PT-1') == '3/4"-PT-1'


def _label(tag, box, tile, whole):
    from pid_extract.extract import Detection
    return Detection("line", tag, 0, box, tile, whole, 0.8)


def test_label_cut_by_both_tiles_is_joined():
    from pid_extract.merge import merge_detections
    items = merge_detections([_label('6"-WG-10-4001-A1', (10, 0, 20, 80), "a", False),
                              _label("WG-10-4001-A1B", (10, 15, 20, 100), "b", False)])
    assert [i.tag for i in items] == ['6"-WG-10-4001-A1B']
    assert items[0].box == (10, 0, 20, 100)


def test_different_labels_are_not_joined():
    from pid_extract.merge import merge_detections
    assert len(merge_detections([_label('6"-WG-10-4001-A1B', (10, 0, 20, 80), "a", False),
                                 _label('8"-WG-10-4002-A1B', (10, 15, 20, 100), "b", True)])) == 2


def test_nozzles_without_a_schedule_are_listed():
    from pid_extract.lists import nozzle_list
    from pid_extract.merge import Item, Table
    marks = [Item(t, "nozzle", t, 0, (0, 0, 5, 5), 0.9, {}, ["a"]) for t in ("N2", "K3A/B")]
    assert [r["nozzle"] for r in nozzle_list(marks, [])] == ["K3A/B", "N2"]
    table = Table(0, (0, 0, 9, 9), "NOZZLES V-1", ["MARK", "SIZE", "SERVICE"], [["N2", '4"', "OUTLET"]], ["a"])
    rows = nozzle_list(marks, [table])
    assert [r["nozzle"] for r in rows] == ["N2", "K3A/B"] and "not in the nozzle schedule" in rows[1]["flags"]


def test_cut_off_or_missing_tool_calls(tmp_path):
    from types import SimpleNamespace as NS

    import pytest

    from pid_extract.config import Settings
    from pid_extract.llm import ClaudeLLM
    s = Settings(api_key="x", base_url="http://127.0.0.1:9", cache_dir=tmp_path / "c",
                 ledger_path=tmp_path / "l.jsonl", max_run_usd=1)
    llm, sent = ClaudeLLM(s), []
    replies = []

    def create(**kw):
        sent.append(kw)
        return replies.pop(0)
    llm.client = NS(messages=NS(create=create))
    usage = NS(input_tokens=100, output_tokens=10)
    text = NS(content=[NS(type="text", text="hi")], stop_reason="end_turn", usage=usage)
    call = NS(type="tool_use", name="t", input={"items": []})
    args = dict(model="m", system="s", image_png=None, text="q", tool={"name": "t"}, max_tokens=9, tag="x")
    replies[:] = [text, NS(content=[call], stop_reason="max_tokens", usage=usage)]
    assert "cut off" in llm.call_tool(**args)["warnings"][0]
    assert llm.spend.calls == 2 and sent[0]["tool_choice"] == {"type": "auto"}
    assert not list((tmp_path / "c").glob("*.json"))  # incomplete answers are not reused
    replies[:] = [text, text]
    with pytest.raises(RuntimeError, match="no tool call"):
        llm.call_tool(**args)
    assert llm.spend.calls == 4


def test_missed_valves_are_found_from_symbol_size():
    from pid_extract.merge import Item
    from pid_extract.repair import find_valve_suspects
    from pid_extract.vector import Shape

    def circle(x, size=10):
        return Shape("circle", (x, 0, x + size, size))
    valves = [Item(str(x), "valve", None, 0, (x - 2, -2, x + 12, 12), 0.8, {}, ["a"]) for x in (0, 50)]
    shapes = [circle(0), circle(50), circle(100), circle(150, 14), circle(900)]
    found = find_valve_suspects(valves, {0: shapes}, {0: [(-5, -5, 500, 500)]})
    assert [s.box[0] for s in found] == [100]  # right size, not read yet, inside a tile that was read


def test_text_touching_the_tile_edge_counts_as_cut():
    from pid_extract.extract import _at_edge
    assert _at_edge([10, 900, 40, 1000], 1000, 1000) and not _at_edge([10, 900, 40, 980], 1000, 1000)


def _seen(kind, tag, box, tile, whole=True, conf=0.9, **fields):
    from pid_extract.extract import Detection
    return Detection(kind=kind, tag=tag, page=0, box=box, tile=tile, fully_visible=whole, confidence=conf, fields=fields)


def test_pieces_cut_by_a_tile_edge_do_not_become_rows():
    from pid_extract.merge import merge_detections
    items = merge_detections([
        _seen("instrument", "FI-200", (100, 0, 140, 40), "b", letters="FI", number="200"),
        _seen("instrument", None, (99, 0, 112, 40), "a", whole=False, conf=0.3),
        _seen("instrument", "FT-200", (170, 0, 210, 40), "b", letters="FT", number="200"),
        _seen("line", '4"-HC-200-A1', (300, 0, 400, 10), "b"),
        _seen("line", '4"-H', (300, 0, 318, 10), "a", whole=False),
        _seen("equipment", "10-V-200", (0, 100, 500, 300), "a", whole=False),
        _seen("equipment", "00", (420, 100, 800, 300), "b", whole=False, conf=0.5),
    ])
    assert sorted(i.tag for i in items) == ["10-V-200", '4"-HC-200-A1', "FI-200", "FT-200"]
    vessel = next(i for i in items if i.kind == "equipment")
    assert vessel.box == (0, 100, 800, 300) and not any("disagree" in f for i in items for f in i.flags)


def test_neighbouring_vessels_stay_apart():
    from pid_extract.merge import merge_detections
    items = merge_detections([_seen("equipment", "V-1", (0, 0, 100, 50), "a", whole=False),
                              _seen("equipment", "V-2", (90, 0, 200, 50), "b", whole=False)])
    assert len(items) == 2


def test_interlock_with_a_hidden_letter():
    from pid_extract.merge import merge_detections
    got = merge_detections([
        _seen("instrument", "I-7", (0, 0, 30, 30), "a", letters="I", number="7", symbol="diamond"),
        _seen("instrument", "7", (300, 0, 330, 30), "a", conf=0.5, number="7", symbol="diamond"),
        _seen("instrument", "8", (600, 0, 630, 30), "a", conf=0.5, number="8", symbol="diamond")])
    assert sorted(i.tag for i in got) == ["8", "I-7", "I-7"]


def test_internals_garbled_sizes_and_marks_beside_valves():
    from pid_extract.lists import build_lists
    from pid_extract.merge import Item, Table
    def item(kind, tag, box, **f):
        return Item(id=f"{kind}-{tag}", kind=kind, tag=tag, page=0, box=box, confidence=0.9, fields=f, sources=["a"])
    lists = build_lists(
        [item("equipment", "V-1", (0, 0, 500, 200)), item("equipment", "BAFFLE", (50, 50, 60, 100)),
         item("equipment", "FLARE", (900, 0, 950, 50)), item("nozzle", "N1", (0, 0, 9, 9)),
         item("valve", None, (100, 0, 110, 10), text_nearby="K2")]
        + [item("line", t, (0, 0, 50, 5)) for t in ('2"-PT-20-101-A', '3"-PT-20-102-A', "TBA-PT-20-103-A", "BA-PW-20-104-A")],
        [Table(0, (0, 300, 50, 400), "NOZZLES V-1", ["NO", "SIZE"], [["N1", "2"], ["K2", "2"], ["K3", "2"]], ["a"])])
    assert [r["tag"] for r in lists["equipment"]] == ["FLARE", "V-1"]
    assert [bool(r["flags"]) for r in lists["nozzles"]] == [False, False, True]
    garbled = next(r for r in lists["lines"] if r["sequence"] == "104")
    assert garbled["size"] is None and garbled["fluid"] == "PW" and "BA" in garbled["flags"][0]


def test_line_numbers_in_other_styles():
    a = parse_line_number("MNc 47121 75HB13 80")
    assert (a["size"], a["sequence"], a["pipe_class"]) == ("80", "47121", "75HB13")
    b = parse_line_number('1-1/2"-N2-CU1-0301-02')
    assert (b["size"], b["fluid"], b["sequence"], b["pipe_class"]) == ('1-1/2"', "N2", "02", "CU1")


def test_stacked_connectors_with_the_same_cut_tag_stay_apart():
    from pid_extract.merge import merge_detections
    got = merge_detections(
        [_seen("off_page", f"PID-010{n}", (0, 50 * n, 140, 50 * n + 28), "a") for n in (1, 2, 3)]
        + [_seen("off_page", "PID-010", (0, 50 * n, 90, 50 * n + 28), "b", whole=False) for n in (1, 2, 3)])
    assert sorted(i.tag for i in got) == ["PID-0101", "PID-0102", "PID-0103"]


def test_tags_of_valves_are_not_line_numbers():
    from pid_extract.merge import merge_detections
    got = merge_detections(
        [_seen("line", f'2"-P-HC3-0400-1{n}', (0, 100 * n, 90, 100 * n + 8), "a") for n in range(5)]
        + [_seen("valve", f"CH-0400-0{n}", (300, 100 * n, 320, 100 * n + 10), "a", valve_type="check") for n in (1, 2)]
        + [_seen("line", "CH-0400-03", (300, 400, 350, 408), "a"), _seen("valve", None, (310, 412, 330, 422), "a", valve_type="check")])
    assert sum(i.kind == "line" for i in got) == 5
    assert sorted(i.tag for i in got if i.kind == "valve") == ["CH-0400-01", "CH-0400-02", "CH-0400-03"]


def test_a_valve_named_by_the_bubble_beside_it_is_one_valve():
    from pid_extract.lists import build_lists
    from pid_extract.merge import merge_detections, pair_valve_bubbles
    dets = []
    for n, y in enumerate((100, 160)):
        dets += [_seen("instrument", None, (0, y, 36, y + 36), "a", letters="XV", number=f"04000{n + 1}", symbol="circle"),
                 _seen("valve", None, (50, y + 28, 70, y + 40), "a", valve_type="ball"),
                 _seen("valve", None, (50, y + 5, 70, y + 40), "b", valve_type="on-off actuated")]
    dets += [_seen("valve", f"HV-0400-0{n}", (300, 60 * n, 320, 60 * n + 10), "a", valve_type="ball") for n in (1, 2, 3)]
    items = merge_detections(dets)
    pair_valve_bubbles(items)
    lists = build_lists(items, [])
    assert sorted(r["tag"] for r in lists["valves"]) == ["HV-0400-01", "HV-0400-02", "HV-0400-03", "XV-0400-01", "XV-0400-02"]
    assert sorted(r["tag"] for r in lists["instruments"]) == ["XV-0400-01", "XV-0400-02"]  # hand valves are not instruments


def test_equipment_table_with_one_column_for_two_pumps():
    from pid_extract.lists import build_lists
    from pid_extract.merge import Item, Table
    pumps = [Item(id=t, kind="equipment", tag=t, page=0, box=(n * 100, 0, n * 100 + 50, 50), confidence=0.9, fields={}, sources=["a"])
             for n, t in enumerate(("P-1", "P-2", "P-3"))]
    table = Table(0, (0, 500, 300, 600), None, ["TAG", "P-1", "P-2 / P-3", "V..."],
                  [["NAME", "METERING PUMP", "TRANSFER PUMP", "VES..."]], ["a"])
    assert [r["description"] for r in build_lists(pumps, [table])["equipment"]] == ["METERING PUMP", "TRANSFER PUMP", "TRANSFER PUMP"]


def test_the_same_remark_on_everything_becomes_one():
    from pid_extract.validate import _finding, _summarise
    found = [_finding("warning", "fail position", f"V{n}", [f"VLV-{n}"]) | {"about": "valves have no fail position"} for n in range(8)]
    assert len(_summarise([dict(f) for f in found], {"fail position": 8})) == 1
    assert len(_summarise([dict(f) for f in found], {"fail position": 40})) == 8
