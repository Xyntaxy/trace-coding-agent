"""Studio API projections exercise real sessions, project-scoped stores and the checkpoint gate."""

import csv
import json
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest

from trace_agent import cli
from trace_agent.llm import MockModelClient, ModelMessage, ModelUsage
from trace_agent.memory import MemoryService
from trace_agent.session import AgentSession
from trace_agent.studio import EvaluationRun
from trace_agent.tools import ToolRouter, ToolRuntime
from trace_agent.ui import AgentWebApp, make_handler


def session(root, *, client=None, memory=None, trace=lambda _: None):
    return AgentSession(
        client or MockModelClient([ModelMessage(content="reviewed", usage=ModelUsage(87, 3, 90))]),
        ToolRouter(ToolRuntime(root)),
        memory=memory,
        trace=trace,
    )


@pytest.fixture(autouse=True)
def stores(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_CHECKPOINT_DIR", str(tmp_path / "checkpoints"))
    monkeypatch.setenv("TRACE_OBSERVATION_DIR", str(tmp_path / "observations"))


@contextmanager
def http(app, **config):
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app, **config))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def api(route, body=None, headers=None, **query):
        request = Request(
            f"http://127.0.0.1:{server.server_port}/api/{route}?" + urlencode(query),
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json", **(headers or {})},
        )
        try:
            with urlopen(request, timeout=10) as r:
                return r.status, json.load(r)
        except HTTPError as e:
            return e.code, json.load(e)

    try:
        yield api
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_cli_and_browser_contract_report_and_current_proof(tmp_path, monkeypatch):
    root = tmp_path / "work"
    task = "inspect registry.py"
    contract = {"kind": "read_only"}
    config = tmp_path / "contract.json"
    config.write_text(json.dumps(contract))
    terminal = session(root)
    monkeypatch.setattr(cli, "create_session", lambda *a, **kw: terminal)
    monkeypatch.setattr(
        sys, "argv", ["trace-agent", "--workspace", str(root), "--contract", str(config), task]
    )
    with pytest.raises(SystemExit) as done:
        cli.main()
    assert done.value.code == 0
    direct = terminal.last_report.to_dict()
    agent = session(root)
    with http(AgentWebApp(agent)) as api:
        status, s = api(
            "send", {"task": task, "contract": contract, "checkpoint_id": "inspect"}, view="studio"
        )
        assert status == 200 and s["report"] is None and s["reports"][0]["status"] == direct["status"]
        status, report = api("report", turn=1)
        assert report == json.loads(agent.last_report.to_json())
        assert (
            report["context_steps"] == direct["context_steps"]
            and report["model_usage"] == direct["model_usage"]
        )
        assert report["acceptance"]["status"] == direct["acceptance"]["status"] == "accepted"
        assert api("verification", turn=1)[1]["attempts"][0]["current"]
        (root / "registry.py").write_text("change")
        assert api("verification", turn=1)[1]["status"] == "invalidated"
        assert api("report", turn=1)[1]["acceptance"]["status"] == "accepted"
        assert api("checkpoints")[1][0]["lifecycle"] == "succeeded"
        assert api("events")[1]["events"][-1]["turn"] == 1


def test_sessions_scope_memory_observations_and_evaluation(tmp_path):
    a, b = (tmp_path / name for name in ("A", "B"))
    database = tmp_path / "shared.db"

    def factory(root):
        return session(root, memory=MemoryService(root, database=database, trace=lambda _: None))

    agent = factory(a)
    ref = agent.observations.save("session evidence")
    app = AgentWebApp(agent)
    with http(app, factory=factory, workspaces=[b]) as api:
        assert api("send", {"task": "review workspace"})[0] == 200
        page = api("memory")[1]
        assert page["rows"]
        source = page["rows"][0]["node_id"]
        peer = api("sessions", {"workspace": str(a)})[1]["handle"]
        other = api("sessions", {"workspace": str(b)})[1]["handle"]
        assert api("observation", ref=source, session=peer)[0] == 200
        assert api("observation", ref=ref, session=peer)[0] == 400
        assert api("observation", ref=source, session=other)[0] == 400
        assert api("memory", session=other)[1]["rows"] == []
        assert api("report", turn=1, session=other)[0] == 400
        assert api("evaluation", session=other)[0] == 404
        assert api("evaluation")[1]["rows"] == []
        assert api("state", session="missing")[0] == 404
        assert api("sessions", {"workspace": str(tmp_path)})[0] == 400
        assert len(api("sessions")[1]["sessions"]) == 3


def test_pause_and_resume_use_original_checkpoint_budget(tmp_path):
    agent = session(tmp_path / "work")
    app = AgentWebApp(agent)
    app._upstream_trace = (
        lambda event: agent.request_pause() if event.startswith("[CHECKPOINT] ready step=0") else None
    )
    with http(app, factory=session) as api:
        assert (
            api("send", {"task": "inspect", "contract": {"kind": "read_only"}, "checkpoint_id": "turn"})[0]
            == 200
        )
        state = api("checkpoint", id="turn")[1]
        assert state["lifecycle"] == "paused"
        assert state["budget"]["remaining"] == agent.max_steps
        fresh = api("sessions", {"workspace": str(tmp_path / "work")})[1]["handle"]
        status, data = api("resume", {"checkpoint_id": "turn"}, session=fresh)
        assert status == 200 and data["session"]["id"] == agent.session_id and data["handle"] == fresh
        assert (
            data["report"]["acceptance"]["status"] == "accepted"
            and api("checkpoint", id="turn")[1]["budget"]["remaining"] == agent.max_steps - 1
        )
        assert api("resume", {"checkpoint_id": "turn"}, session=fresh)[0] == 409


def test_unknown_tool_effect_cannot_resume_via_web(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    ledger = work / "ledger.txt"
    ledger.write_text("")
    script = Path(__file__).resolve().parents[1] / "scripts/checkpoint_replay.py"
    run = subprocess.run(
        [sys.executable, str(script), "--worker", str(tmp_path), "original", "after_effect"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert run.returncode == 87, run.stderr
    with http(AgentWebApp(session(work))) as api:
        checkpoint = api("checkpoints")[1][0]
        assert checkpoint["lifecycle"] == "waiting_review" and checkpoint["call"]["name"] == "run_command"
        assert api("resume", {"checkpoint_id": "original"})[0] == 409
        assert ledger.read_text().splitlines() == ["entry"]


def test_origin_contract_and_credential_boundaries(tmp_path, monkeypatch):
    agent = session(tmp_path / "work")
    key = "synthetic-test-credential"
    monkeypatch.setenv("OPENAI_API_KEY", key)
    app = AgentWebApp(agent)
    ref = agent.observations.save("x" * 1496 + key + "z" * 1500)
    with http(app) as api:
        assert api("observation", ref=ref)[1]["content"] == "[redacted]"
        assert api("observation", ref=ref, offset=1500)[1]["content"] == ""
        assert api("send", {"task": "x", "contract": {"kind": "code", "check_argv": []}})[0] == 400
        for header in ({"Origin": "https://other.invalid"}, {"Host": "other.invalid"}):
            assert api("send", {"task": "x"}, headers=header)[0] == 403
        hidden = "example-hidden-value"
        assert hidden not in json.dumps(app.public({"reasoning": hidden, "refresh_token": hidden}))
        assert app.public("https://demo:" + hidden + "@example.invalid") == "[redacted]"
        assert not agent.client.calls
        assert api("send", {"task": key})[0] == 200
        for route, params in [("state", {}), ("report", {"turn": 1}), ("events", {})]:
            assert key not in json.dumps(api(route, **params))


def test_evaluation_raw_matching_and_operator_scope(tmp_path):
    root = tmp_path / "run"
    raw = root / "trial" / "rows.jsonl"
    raw.parent.mkdir(parents=True)
    row = {
        "task": "inspect",
        "strategy": "budget",
        "provider": "scripted",
        "suite": "context",
        "raw": "trial/rows.jsonl",
    }
    (root / "results.jsonl").write_text(json.dumps(row))
    (root / "summary.json").write_text('[{"suite":"context","trials":1}]')
    raw.write_text(
        "\n".join(
            json.dumps({**row, "strategy": strategy, "score": n})
            for n, strategy in enumerate(["full", "budget"])
        )
    )
    view = EvaluationRun(root)
    assert view.view()["summary"][0]["trials"] == 1 and view.view(0)["raw"]["score"] == 1
    (root / "results.jsonl").unlink()
    stream = root / "results.csv"
    with stream.open("w", newline="") as f:
        writer = csv.DictWriter(f, list(row))
        writer.writeheader()
        writer.writerow(row)
    assert view.view()["format"] == "csv" and view.view(0)["row"] == row
    raw.unlink()
    outside = tmp_path / "elsewhere"
    outside.write_text("{}")
    raw.symlink_to(outside)
    with pytest.raises(ValueError):
        view.view(0)


def test_only_one_active_session_per_workspace(tmp_path):
    entered = threading.Event()
    release = threading.Event()

    class Slow(MockModelClient):
        def complete(self, messages, tools):
            entered.set()
            assert release.wait(8)
            return super().complete(messages, tools)

    root = tmp_path / "work"
    app = AgentWebApp(session(root, client=Slow([ModelMessage(content="ok")])))
    with http(app, factory=session) as api:
        peer = api("sessions", {"workspace": str(root)})[1]["handle"]
        run = threading.Thread(target=lambda: api("send", {"task": "slow"}))
        run.start()
        try:
            assert entered.wait(3)
            assert api("send", {"task": "second"}, session=peer)[0] == 409
            assert api("state", session=peer)[1]["session"]["turns"] == 0
        finally:
            release.set()
            run.join()
        assert api("send", {"task": "second"}, session=peer)[0] == 200


def test_memory_page_lists_real_edges_and_excludes_other_projects(tmp_path):
    from trace_agent.memory.models import MemoryEdge, MemoryNode
    from trace_agent.studio import memory_page

    shared = tmp_path / "shared.db"
    services = [MemoryService(tmp_path / name, database=shared) for name in ("one", "two")]
    for i, m in enumerate(services):
        task = m.begin_task("scan")
        m.store.put_node(MemoryNode(f"fact-{i}", m.project_id, task, "L2", "fact", f"project {i}"))
        m.store.put_node(MemoryNode(f"l0:source-{i}", m.project_id, task, "L0", "tool_result", "text"))
        m.store.put_edge(MemoryEdge(f"fact-{i}", f"l0:source-{i}", "DERIVED_FROM", task, "2026-01-01"))
        m.store.put_edge(MemoryEdge(f"fact-{i}", "l0:source-0", "SUMMARIZES", task, "2026-01-01"))
    rows = memory_page(services[1], "L2", 0)["rows"]
    assert len(rows) == 1
    assert rows[0]["preview"] == "project 1" and rows[0]["edges"] == [
        {"target": "l0:source-1", "relation": "DERIVED_FROM"}
    ]
