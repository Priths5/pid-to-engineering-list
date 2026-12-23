"""Excel export: table titles read off a drawing must become valid, unique sheet names."""
from openpyxl import load_workbook

from pid_extract.export import _sheet_name, to_excel


def _export(tmp_path, titles):
    run = {"meta": {"source": "x.pdf", "created": "now", "model": "fake"}, "lists": {"instruments": []},
           "tables": [{"title": t, "columns": ["A"], "rows": [[str(i)]]} for i, t in enumerate(titles)]}
    return load_workbook(to_excel(run, tmp_path / "lists.xlsx"))


def test_table_title_with_slash(tmp_path):
    wb = _export(tmp_path, ["Nozzles / connections"])
    assert wb.sheetnames == ["Summary", "Instrument list", "Table Nozzles connections"]


def test_titles_that_collide_after_cleaning(tmp_path):
    long = "Equipment design data schedule "
    wb = _export(tmp_path, ["Notes/A", "NOTES:a", long + "1", long + "2", None, "/?*"])
    names = wb.sheetnames
    assert len({n.casefold() for n in names}) == len(names) == 8
    assert all(len(n) <= 31 for n in names)
    assert [wb[n]["A2"].value for n in names[2:]] == ["0", "1", "2", "3", "4", "5"], "no table lost"


def test_sheet_name_rules():
    assert _sheet_name("a\\b/c?d*e[f]g:h", []) == "a b c d e f g h"
    assert _sheet_name("'quoted'", []) == "quoted"
    assert _sheet_name(" ' ", []) == "Sheet"
    assert _sheet_name("INSTRUMENT LIST", ["Instrument list"]) == "INSTRUMENT LIST (2)"
