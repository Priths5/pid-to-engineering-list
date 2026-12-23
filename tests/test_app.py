"""The web app's API, on demo data: no key, no network, no spend."""
import io
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from pid_extract import server
from pid_extract.config import Settings
from pid_extract.demo import DemoLLM
from pid_extract.pipeline import run

PDF = Path(__file__).parent.parent / "samples" / "hp_separator_20VA301.pdf"


@pytest.fixture(scope="session")
def demo_run(tmp_path_factory):
    out = tmp_path_factory.mktemp("demo")
    s = Settings()
    run(str(PDF), out, DemoLLM(str(PDF), s), s, progress=lambda *_: None)
    return out


@pytest.fixture
def runs(demo_run, tmp_path):
    d = tmp_path / "runs" / "demo"
    d.mkdir(parents=True)
    for f in demo_run.iterdir():
        (d / f.name).write_bytes(f.read_bytes())
    return d.parent


def client(runs):
    return TestClient(server.create_app(runs), base_url="http://127.0.0.1", headers={"X-PID-App": "1"})


def row(run, row_id):
    return next(r for rows in run["lists"].values() for r in rows if r["row_id"] == row_id)


def test_review_survives_restart_and_leaves_model_output_alone(runs):
    before = (runs / "demo" / "run.json").read_bytes()
    c = client(runs)
    c.put("/api/runs/demo/rows/INST-001", json={"status": "accepted"}).raise_for_status()
    c.put("/api/runs/demo/rows/INST-002", json={"status": "pending", "edits": {"tag": "TIT-555A"}}).raise_for_status()
    c.put("/api/runs/demo/rows/INST-003", json={"status": "rejected", "note": "not a tag"}).raise_for_status()
    r = client(runs).get("/api/runs/demo").json()
    assert row(r, "INST-001")["status"] == "accepted"
    edited = row(r, "INST-002")
    assert (edited["status"], edited["letters"], edited["loop"]) == ("edited", "TIT", "555")
    assert edited["original"]["tag"] != "TIT-555A"
    assert row(r, "INST-003")["review_note"] == "not a tag"
    assert (runs / "demo" / "run.json").read_bytes() == before


def test_undo_restores_the_model_row(runs):
    c = client(runs)
    was = row(c.get("/api/runs/demo").json(), "INST-002")
    c.put("/api/runs/demo/rows/INST-002", json={"status": "pending", "edits": {"tag": "X-1"}})
    now = c.put("/api/runs/demo/rows/INST-002", json={"status": "pending", "edits": {}}).json()
    assert row(now, "INST-002") == was


def test_bad_changes_are_refused(runs):
    c = client(runs)
    put = lambda rid, body: c.put(f"/api/runs/demo/rows/{rid}", json=body).status_code  # noqa: E731
    assert put("INST-999", {"status": "accepted"}) == 400
    assert put("INST-001", {"status": "nonsense"}) == 400
    assert put("INST-001", {"status": "pending", "edits": {"row_id": "x"}}) == 400
    assert put("INST-001", {"status": "pending", "edits": {"tag": "x" * 5000}}) == 400
    assert not (runs / "demo" / "review.json").exists()


def test_add_and_remove_row(runs):
    c = client(runs)
    res = c.post("/api/runs/demo/rows", json={"list": "valves", "page": 0, "box": [200, 180, 100, 100]}).json()
    rid = res["row_id"]
    assert row(res["run"], rid)["occurrences"][0]["box"] == [100, 100, 200, 180]
    r = c.put(f"/api/runs/demo/rows/{rid}", json={"status": "edited", "edits": {"tag": "HV-1"}}).json()
    assert row(r, rid)["tag"] == "HV-1"
    assert c.post("/api/runs/demo/rows", json={"list": "valves", "page": 7, "box": [1, 1, 50, 50]}).status_code == 400
    assert c.post("/api/runs/demo/rows", json={"list": "valves", "page": 0, "box": [-90, -90, -5, -5]}).status_code == 400
    assert c.delete("/api/runs/demo/rows/INST-001").status_code == 400
    assert rid not in c.delete(f"/api/runs/demo/rows/{rid}").text


def test_checks_follow_the_review(runs):
    c = client(runs)
    f = next(f for f in c.get("/api/runs/demo").json()["findings"] if f["check"] == "fail position")
    vid = f["rows"][0]
    after = c.put(f"/api/runs/demo/rows/{vid}", json={"status": "pending", "edits": {"position": "FC"}}).json()
    assert f not in after["findings"]


def test_export(runs):
    c = client(runs)
    model_tag = row(c.get("/api/runs/demo").json(), "INST-002")["tag"]
    c.put("/api/runs/demo/rows/INST-002", json={"status": "pending", "edits": {"tag": "=1+1"}})
    c.put("/api/runs/demo/rows/INST-003", json={"status": "rejected"})
    res = c.get("/api/runs/demo/export.xlsx")
    wb = load_workbook(io.BytesIO(res.content))
    ws = wb["Instrument list"]
    head = [x.value for x in ws[1]]
    rows = {r[0].value: dict(zip(head, r)) for r in ws.iter_rows(min_row=2)}
    assert "INST-003" not in rows and wb["Rejected rows"]["A2"].value == "INST-003"
    assert (rows["INST-002"]["Tag"].value, rows["INST-002"]["Tag"].data_type) == ("=1+1", "s"), "text, not a formula"
    assert model_tag in rows["INST-002"]["Model read (before edits)"].value
    assert rows["INST-002"]["Status"].value == "edited" and rows["INST-002"]["Location on sheet (x, y pt)"].value
    assert "DEMO" in wb["Summary"]["A2"].value and "DEMO" in res.headers["content-disposition"]


def test_drawing_tiles_and_crop(runs):
    c = client(runs)
    assert c.get("/api/runs/demo/pages/0/tiles/0/0/0").content[:4] == b"\x89PNG"
    assert c.get("/api/runs/demo/pages/0/tiles/0/999/0").status_code == 404
    assert c.get("/api/runs/demo/pages/5/tiles/0/0/0").status_code == 404
    assert c.get("/api/runs/demo/pages/0/crop?x0=100&y0=100&x1=140&y1=140").content[:4] == b"\x89PNG"
    assert c.get("/api/runs/demo/pages/0/crop?x0=9100&y0=9100&x1=9140&y1=9140").status_code == 400


def test_paths_cannot_leave_the_runs_folder(runs):
    (runs.parent / "secret").mkdir()
    (runs.parent / "secret" / "run.json").write_text("{}")
    c = client(runs)
    for bad in ("..%2Fsecret", "..%5Csecret", "%2e%2e/secret", "..", "_uploads"):
        assert c.get(f"/api/runs/{bad}").status_code == 404, bad
    assert c.post("/api/runs", json={"upload_id": "../secret", "demo": True}).status_code == 404
    up = c.post("/api/uploads?name=..%2F..%5Cevil%20name.pdf", content=PDF.read_bytes()).json()
    assert up["name"] == "evil_name.pdf"
    assert [p.name for p in runs.rglob("*evil*.pdf")] == ["evil_name.pdf"] and not list(runs.parent.glob("*evil*"))


def test_upload_rejects_what_it_cannot_use(runs, monkeypatch):
    c = client(runs)
    assert c.post("/api/uploads?name=a.pdf", content=b"hello").status_code == 400
    assert c.post("/api/uploads?name=a.pdf", content=b"%PDF-1.4 broken").status_code == 400
    monkeypatch.setattr(server, "MAX_UPLOAD", 1000)
    assert c.post("/api/uploads?name=a.pdf", content=PDF.read_bytes()).status_code == 413


def test_other_sites_cannot_drive_the_app(runs):
    app = server.create_app(runs)
    assert TestClient(app, base_url="http://127.0.0.1").put("/api/runs/demo/rows/INST-001", json={"status": "accepted"}).status_code == 403
    assert TestClient(app, base_url="http://evil.example").get("/api/runs").status_code == 400


def test_key_is_required_and_never_sent_to_the_browser(runs, monkeypatch):
    c = client(runs)
    up = c.post("/api/uploads?name=a.pdf", content=PDF.read_bytes()).json()
    values = {"PID_API_KEY": "your-key-here"}
    monkeypatch.setattr(server, "setting", values.get)
    assert "PID_API_KEY" in c.post("/api/runs", json={"upload_id": up["upload_id"]}).json()["detail"]
    values["PID_API_KEY"] = "secret-value-123"
    res = c.get("/api/status")
    assert res.json()["ready"] and "secret-value-123" not in res.text


def _wait(c):
    for _ in range(200):
        job = c.get("/api/job").json()
        if job["state"] != "running":
            return job
        time.sleep(0.2)
    raise AssertionError("job did not finish")


def test_upload_to_demo_run(runs):
    c = client(runs)
    up = c.post("/api/uploads?name=sheet.pdf", content=PDF.read_bytes()).json()
    assert up["tiles"] > 1 and up["est_usd_first_pass"] > 0
    c.post("/api/runs", json={"upload_id": up["upload_id"], "demo": True}).raise_for_status()
    job = _wait(c)
    assert job["state"] == "done" and job["tiles_done"] == job["tiles_total"] == up["tiles"], json.dumps(job)
    assert {r["run_id"] for r in c.get("/api/runs").json()} == {"demo", job["run_id"]}


def _point_at(monkeypatch, tmp_path, port):
    env = {**server.SHELL_ENV, "PID_API_KEY": "dummy", "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}", "NO_PROXY": "127.0.0.1",
           "PID_CACHE_DIR": str(tmp_path / "cache"), "PID_LEDGER": str(tmp_path / "ledger.jsonl")}
    monkeypatch.setattr(server, "SHELL_ENV", env)
    monkeypatch.setattr(server, "getproxies", dict)


def test_unreachable_gateway_is_reported_before_starting(runs, monkeypatch, tmp_path):
    c = client(runs)
    up = c.post("/api/uploads?name=sheet.pdf", content=PDF.read_bytes()).json()
    with socket.socket() as s:  # a port on this computer that nothing listens on
        s.bind(("127.0.0.1", 0))
        _point_at(monkeypatch, tmp_path, s.getsockname()[1])
        res = c.post("/api/runs", json={"upload_id": up["upload_id"]})
    assert res.status_code == 400 and "Could not reach the gateway" in res.json()["detail"]


def test_refused_key_stops_the_run_with_a_clear_error(runs, monkeypatch, tmp_path):
    class Refuse(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(401)
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    gateway = ThreadingHTTPServer(("127.0.0.1", 0), Refuse)
    threading.Thread(target=gateway.serve_forever, daemon=True).start()
    c = client(runs)
    up = c.post("/api/uploads?name=sheet.pdf", content=PDF.read_bytes()).json()
    _point_at(monkeypatch, tmp_path, gateway.server_port)
    c.post("/api/runs", json={"upload_id": up["upload_id"]}).raise_for_status()
    job = _wait(c)
    gateway.shutdown()
    assert job["state"] == "failed" and "refused the key" in job["error"], json.dumps(job)
    assert len(c.get("/api/runs").json()) == 1, "a failed run is not listed"
