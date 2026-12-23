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
