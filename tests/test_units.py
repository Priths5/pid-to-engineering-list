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
