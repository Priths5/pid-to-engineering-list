"""The assistant, with the real SDK talking to a pretend gateway: no key, no network, no spend."""
import json

import anthropic  # noqa: I001
try:  # newer SDK releases use httpx2
    import httpx2 as httpx
except ImportError:
    import httpx
import pytest
from fastapi.testclient import TestClient

from pid_extract import chat, server
from tests.test_app import client, demo_run, row, runs  # noqa: F401  (fixtures)


class Gateway:
    """Replays scripted replies and keeps the requests."""

    def __init__(self, *replies, status=200):
        self.replies, self.sent, self.status = list(replies), [], status

    def __call__(self, request):
        self.sent.append(json.loads(request.content))
        if self.status != 200:
            return httpx.Response(self.status, json={"type": "error", "error": {"type": "x", "message": "no"}})
        blocks = self.replies.pop(0)
        if isinstance(blocks, str):
            blocks = [{"type": "text", "text": blocks}]
        stop = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
        return httpx.Response(200, json={
            "id": "m", "type": "message", "role": "assistant", "model": "m", "content": blocks, "stop_reason": stop,
            "stop_sequence": None, "usage": {"input_tokens": 1000, "output_tokens": 100, "cache_read_input_tokens": 10000}})


def use(name, _id="t1", **args):
    return {"type": "tool_use", "id": _id, "name": name, "input": args}


@pytest.fixture
def real(runs, tmp_path, monkeypatch):  # noqa: F811
    """A run that is not marked as demo, a pretend gateway and a ledger of its own."""
    path = runs / "demo" / "run.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["meta"]["demo"] = False
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(server, "SHELL_ENV", {"PID_API_KEY": "secret-key-1", "ANTHROPIC_BASE_URL": "http://gateway.test"})
    monkeypatch.setattr(server, "unreachable", lambda: None)
    monkeypatch.setenv("PID_LEDGER", str(tmp_path / "ledger.jsonl"))

    def start(*replies, **kw):
        g = Gateway(*replies, **kw)
        monkeypatch.setattr(server, "model_client", lambda: anthropic.Anthropic(
            api_key="secret-key-1", base_url="http://gateway.test", max_retries=0,
            http_client=httpx.Client(transport=httpx.MockTransport(g))))
        return g, client(runs)
    return start


def ask(c, text="What is this?", **kw):
    return c.post("/api/runs/demo/chat", json={"text": text, **kw})


def test_looks_closely_then_answers_and_remembers(real, runs):  # noqa: F811
    g, c = real([{"type": "thinking", "thinking": "", "signature": "sig"}, use("look_closer", row_id="INST-001")],
                "It is [INST-001], not [INST-999].", "Yes.")
    r = ask(c).json()
    answer = r["messages"][1]
    assert answer["text"] == "It is [INST-001], not INST-999."  # an invented row never becomes a link
    assert answer["looks"] == 1 and answer["usd"] > 0 and r["spent"] == pytest.approx(answer["usd"], abs=1e-4)
    second = g.sent[1]["messages"]
    assert second[1]["content"][0]["type"] == "thinking"  # handed back untouched, as the API requires
    result = second[2]["content"][0]
    assert result["tool_use_id"] == "t1" and result["content"][1]["type"] == "image"
    assert g.sent[0]["tool_choice"] == {"type": "auto"}
    ask(c, "Sure?")
    assert "It is [INST-001]" in g.sent[2]["messages"][0]["content"][-1]["text"]
    assert len(client(runs).get("/api/runs/demo/chat").json()["messages"]) == 4  # survives a restart
    assert "secret-key-1" not in c.get("/api/runs/demo/chat").text


def test_sees_the_corrected_lists(real):
    g, c = real("ok")
    c.put("/api/runs/demo/rows/INST-002", json={"status": "pending", "edits": {"tag": "TIT-555A"}})
    c.put("/api/runs/demo/rows/INST-003", json={"status": "rejected"})
    ask(c)
    lines = g.sent[0]["system"][0]["text"].splitlines()
    assert "tag=TIT-555A" in next(x for x in lines if x.startswith("INST-002"))
    assert "rejected" in next(x for x in lines if x.startswith("INST-003"))


def test_suggestions_need_a_close_look_and_change_nothing(real):
    fix = dict(action="edit", row_id="INST-002", column="tag", value="PT-1", reason="Printed PT")
    g, c = real([use("suggest_fix", **fix)], [use("look_closer", row_id="INST-002")],
                [use("suggest_fix", "a", **fix), use("suggest_fix", "b", **{**fix, "column": "row_id"}),
                 use("suggest_fix", "c", action="reject", row_id="NOPE-1", reason="x"),
                 use("suggest_fix", "d", action="missing", list="valves", image=2, box=[10, 10, 60, 60], value="", reason="y"),
                 use("suggest_fix", "e", action="missing", list="valves", image=1, box=[10, 10, 60, 60], reason="z")], "Done.")
    before = c.get("/api/runs/demo").json()
    got = ask(c, check=True).json()["messages"][1]["suggestions"]
    assert g.sent[1]["messages"][2]["content"][0]["is_error"]  # refused: not looked at yet
    assert [s["action"] for s in got] == ["edit", "missing"]
    assert [bool(b.get("is_error")) for b in g.sent[3]["messages"][-1]["content"]] == [False, True, True, False, True]
    o = row(before, "INST-002")["occurrences"][0]["box"]
    assert abs(got[1]["box"][0] - o[0]) < 90 and abs(got[1]["box"][1] - o[1]) < 90  # pixels mapped back to the page
    assert c.get("/api/runs/demo").json()["lists"] == before["lists"]


def test_issue_can_be_added_to_checks_and_dismissed(real):
    _, c = real([use("report_issue", severity="warning", likely="drawing", message="Loop 1 has no valve", evidence="Seen at [INST-001]",
                     row_ids=["INST-001", "FAKE-1"])], "One issue.")
    issue = ask(c, check=True).json()["messages"][1]["issues"][0]
    assert "[" not in issue["evidence"] and issue["rows"] == ["INST-001"] and issue["seen"] is False
    body = {"severity": "warning", "message": issue["message"], "rows": issue["rows"]}
    added = [f for f in c.post("/api/runs/demo/findings", json=body).json()["findings"] if f.get("id")]
    assert [f["message"] for f in added] == ["Loop 1 has no valve"]
    assert c.post("/api/runs/demo/findings", json={**body, "rows": ["FAKE-1"]}).status_code == 400
    left = c.delete(f"/api/runs/demo/findings/{added[0]['id']}").json()["findings"]
    assert not [f for f in left if f.get("id")]


def test_looks_are_limited(real):
    looks = [[use("look_closer", f"t{i}", row_id="INST-001")] for i in range(chat.MAX_LOOKS["ask"])]
    g, c = real(*looks, "Enough.")
    assert ask(c).json()["messages"][1]["looks"] == chat.MAX_LOOKS["ask"]
    assert g.sent[-1]["tool_choice"] == {"type": "none"}


def test_spending_stops_at_the_limit_even_after_clearing(real, monkeypatch):
    g, c = real("One.", "Two.")
    monkeypatch.setitem(server.SHELL_ENV, "PID_MAX_CHAT_USD", "0.004")
    assert ask(c).status_code == 200
    assert c.delete("/api/runs/demo/chat").json()["messages"] == []
    r = ask(c)
    assert r.status_code == 400 and "PID_MAX_CHAT_USD" in r.json()["detail"] and len(g.sent) == 1


@pytest.mark.parametrize("status,words", [(401, "refused the key"), (429, "budget"), (402, "budget")])
def test_gateway_errors_are_explained_and_not_saved(real, status, words):
    _, c = real(status=status)
    r = ask(c)
    assert r.status_code == 502 and words in r.json()["detail"] and "secret-key-1" not in r.text
    assert c.get("/api/runs/demo/chat").json()["messages"] == []


def test_demo_runs_never_call_a_model(runs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "model_client", lambda: pytest.fail("called the model"))
    r = ask(client(runs), check=True).json()
    assert r["demo"] and "No model was asked" in r["messages"][1]["text"] and r["messages"][1]["usd"] == 0


def test_only_the_app_may_ask(runs):  # noqa: F811
    c = TestClient(server.create_app(runs), base_url="http://127.0.0.1")
    assert c.post("/api/runs/demo/chat", json={"text": "hi"}).status_code == 403
    assert client(runs).post("/api/runs/demo/chat", json={"text": "  "}).status_code == 400


def test_partial_runs_are_described_as_partial(runs):  # noqa: F811
    data = json.loads((runs / "demo" / "run.json").read_text(encoding="utf-8"))
    assert "Only part" not in chat.describe_run(data)
    data["meta"].update(partial=True, read_areas=[{"page": 0, "box": [0, 0, 9, 9]}])
    assert "Only part of the sheet was read" in chat.describe_run(data)
