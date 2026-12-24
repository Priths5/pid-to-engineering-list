"""Pipe tracing on small invented drawings, written here as PDF line work."""
from pid_extract.lists import build_lists
from pid_extract.merge import Item
from pid_extract.trace import trace_pdf

H = 600


def _pdf(path, lines, arrows=()):
    """A one-page vector PDF. Points are given from the top left, as everywhere in the app."""
    ops = ["1.5 w"] + [f"{a} {H - b} m {c} {H - d} l S" for a, b, c, d in lines]
    for x, y in arrows:  # filled, pointing right
        ops.append(f"{x + 5} {H - y} m {x - 5} {H - y + 3} l {x - 5} {H - y - 3} l h f")
    stream = "\n".join(ops).encode()
    objs = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 800 {H}]/Contents 4 0 R>>".encode(),
            f"<</Length {len(stream)}>>stream\n".encode() + stream + b"\nendstream"]
    out, at = b"%PDF-1.4\n", []
    for n, o in enumerate(objs, 1):
        at.append(len(out))
        out += f"{n} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{a:010d} 00000 n \n".encode() for a in at)
    path.write_bytes(out + f"trailer<</Size {len(objs) + 1}/Root 1 0 R>>\nstartxref\n{xref}\n%%EOF".encode())
    return str(path)


def _item(kind, tag, cx, cy, w=20, h=20, **f):
    return Item(id=f"{kind}-{tag}-{cx}-{cy}", kind=kind, tag=tag, page=0, box=(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2),
                confidence=0.9, fields=f, sources=["a"])


def _bowtie(x, y):
    return [(x - 10, y - 6, x + 10, y + 6), (x - 10, y + 6, x + 10, y - 6), (x - 10, y - 6, x - 10, y + 6), (x + 10, y - 6, x + 10, y + 6)]


def _trace(tmp_path, lines, items, arrows=()):
    trace_pdf(_pdf(tmp_path / "d.pdf", lines, arrows), items, [], {0: [(0, 0, 800, H)]})
    return build_lists(items, [])


def _sheet(second_label=None):
    """One pipe from an arrow box to a nozzle, with a valve on it, and a second pipe crossing without joining."""
    lines = [(100, 300, 290, 300), (310, 300, 600, 300), *_bowtie(300, 300), (450, 100, 450, 500)]
    lines += [(650, 400 + 12 * n, 760, 400 + 12 * n) for n in range(15)]  # a ruled table, as most sheets have
    items = [_item("off_page", "FROM FEED", 70, 300, 60, 20), _item("nozzle", "N1", 612, 300, 20, 12),
             _item("line", '4"-HC-100-A1', 200, 292, 90, 8), _item("valve", None, 300, 300, 22, 14, valve_type="gate")]
    if second_label:
        items.append(_item("line", second_label, 442, 200, 8, 90))
    return lines, items


def test_valve_line_ends_and_connector_come_from_the_pipe(tmp_path):
    lines, items = _sheet('2"-CW-200-B1')
    got = _trace(tmp_path, lines, items, arrows=[(400, 300)])
    assert got["valves"][0]["line_number"] == '4"-HC-100-A1'
    line = next(r for r in got["lines"] if r["line_number"] == '4"-HC-100-A1')
    assert "FROM FEED" in line["from"] and "N1" in line["to"]
    assert got["tie_ins"][0]["line_number"] == '4"-HC-100-A1'
    trace = got["valves"][0]["trace"]["line_number"]
    assert trace["path"] and trace["how"] and 0 < trace["confidence"] <= 1  # shown to the reviewer


def test_direction_is_not_guessed_without_an_arrow(tmp_path):
    lines, items = _sheet()
    line = _trace(tmp_path, lines, items)["lines"][0]
    assert not line["from"] and not line["to"] and "no flow arrow" in line["trace"]["from"]["how"]


def test_a_pipe_without_a_number_leaves_the_valve_blank(tmp_path):
    lines, items = _sheet()
    lines += [(100, 450, 190, 450), (210, 450, 400, 450), *_bowtie(200, 450)]
    items.append(_item("valve", None, 200, 450, 22, 14, valve_type="gate"))
    low = next(r for r in _trace(tmp_path, lines, items)["valves"] if r["occurrences"][0]["box"][1] > 400)
    assert not low["line_number"] and low["trace"]["line_number"]["how"]


def test_a_page_without_line_work_keeps_the_model_reading(tmp_path):
    items = [_item("valve", "HV-1", 300, 300, 22, 14, valve_type="gate", line_number='4"-HC-100-A1'),
             _item("line", '4"-HC-100-A1', 200, 292, 90, 8)]
    assert _trace(tmp_path, [], items)["valves"][0]["line_number"] == '4"-HC-100-A1'
