"""Harness regressions use local fixtures and an in-memory HTTP transport."""

import csv
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from bench.fixtures import CATALOG, PILOT, materialize, score  # noqa: E402
from bench.live import WireLedger  # noqa: E402
from bench.trials import TrialRouter, trial  # noqa: E402
from evaluate import outcome  # noqa: E402


def test_frozen_scope_and_fresh_grader(tmp_path):
    spec = CATALOG["tasks"]["calculator"]
    work = tmp_path / "work"
    original = materialize(spec, work)
    assert original["calculator.py"] == "d4cfffb59d3633f0a7758981c5cfefbdf7faf012437f59188b842cb8c8acfef2"
    assert not (work / "test_independent.py").exists()
    passed, detail = score(spec, work, original, tmp_path / "external")
    assert not passed and "failed" in detail
    (work / "test_contract.py").write_text("")
    assert score(spec, work, original, tmp_path / "other") == (False, "out_of_scope")


def test_tool_budget_and_permissions(tmp_path):
    from bench.trials import ResourceLimit

    router = TrialRouter(tmp_path, ["answer.txt"], 2, True)
    for name, args in [
        ("run_command", {"command": "echo example"}),
        ("write_file", {"path": "test.py", "content": "modified"}),
    ]:
        assert not json.loads(router.execute(name, json.dumps(args)))["ok"]
    with pytest.raises(ResourceLimit):
        router.execute("list_files", "{}")
    assert not (tmp_path / "test.py").exists()


def test_context_control_uses_same_input_ceiling(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_OBSERVATION_DIR", str(tmp_path / "pages"))
    full = trial(tmp_path / "full", "diagnostics", "full_history")
    bounded = trial(tmp_path / "bounded", "diagnostics", "budget_context")
    assert full["initial"] == bounded["initial"]
    assert full["status"] == "context_budget_exceeded" and not full["scored"]
    assert bounded["status"] == "completed" and bounded["scored"]
    assert max(full["peak"], bounded["peak"]) <= PILOT["estimated_input_limit_per_post"]


@pytest.mark.parametrize(
    ("status", "scored", "expected"),
    [
        ("waiting_review", True, "waiting_review"),
        ("completed", False, "acceptance_failed"),
        ("model_error", False, "execution_failure"),
        ("step_limit", True, "budget_exhausted"),
    ],
)
def test_external_score_cannot_override_lifecycle(status, scored, expected):
    assert outcome(dict(status=status, scored=scored)) == expected


def wire_request(model=None, text="hello"):
    body = dict(
        model=model or PILOT["model"],
        tools=[],
        messages=[dict(role="user", content=text)],
        max_completion_tokens=PILOT["output_limit_per_post"],
    )
    return httpx.Request("POST", PILOT["base_url"] + "/chat/completions", json=body)


def test_count_failed_attempts_across_workers_and_refuse_route_change(tmp_path, monkeypatch):
    monkeypatch.setitem(PILOT, "posts_total", 2)
    monkeypatch.setitem(PILOT, "posts_per_arm", 1)
    a = WireLedger(tmp_path, "diagnostics", "full_history")
    with pytest.raises(RuntimeError, match="route_mismatch"):
        a.request(wire_request(model="different"))
    a.request(wire_request())
    with pytest.raises(RuntimeError, match="authentication_failure"):
        a.response(httpx.Response(401))
    with pytest.raises(RuntimeError, match="budget_exhausted"):
        WireLedger(tmp_path, a.task, a.arm).request(wire_request())
    b = WireLedger(tmp_path, "registry-changed", "memory_off")
    b.request(wire_request())
    with pytest.raises(RuntimeError, match="budget_exhausted"):
        WireLedger(tmp_path, "diagnostics", "budget_context").request(wire_request())
    assert [r["seq"] for r in map(json.loads, a.path.read_text().splitlines()) if r["kind"] == "attempt"] == [
        1,
        2,
    ]


@pytest.mark.parametrize(
    ("model", "usage", "reason"),
    [
        ("other", dict(prompt_tokens=1, completion_tokens=1, total_tokens=2), "route_mismatch"),
        (PILOT["model"], {}, "missing_usage"),
        (
            PILOT["model"],
            dict(prompt_tokens=17000, completion_tokens=1, total_tokens=17001),
            "budget_exhausted",
        ),
    ],
)
def test_post_response_guard(tmp_path, model, usage, reason):
    meter = WireLedger(tmp_path, "diagnostics", "full_history")
    with pytest.raises(RuntimeError, match=reason):
        meter.response(httpx.Response(200, json=dict(model=model, usage=usage)))


def test_sdk_pilot_wire_and_redaction(tmp_path, monkeypatch):
    calls = []

    def reply(request):
        calls.append(request.url.path)
        return httpx.Response(
            200,
            json=dict(
                id="local",
                object="chat.completion",
                created=1,
                model=PILOT["model"],
                choices=[
                    dict(index=0, finish_reason="stop", message=dict(role="assistant", content="sample"))
                ],
                usage=dict(prompt_tokens=10, completion_tokens=1, total_tokens=11),
            ),
        )

    monkeypatch.setenv("OPENAI_API_KEY", "fixture-only-private-value")
    ledger = WireLedger(tmp_path, "diagnostics", "full_history")
    monkeypatch.setenv("OPENAI_BASE_URL", PILOT["base_url"])
    client = ledger.client(transport=httpx.MockTransport(reply))
    try:
        assert client.client.max_retries == 0
        message = client.complete([dict(role="user", content="private-fixture-text")], [])
    finally:
        client.client.close()
    assert calls == ["/v1/chat/completions"] and message.usage.total_tokens == 11 and ledger.posts == 1
    text = ledger.path.read_text()
    assert "fixture-only-private-value" not in text and "private-fixture-text" not in text


def cli(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "evaluate.py"), *map(str, args)],
        text=True,
        capture_output=True,
        env=dict(os.environ, PYTHONPATH=str(SCRIPTS.parent / "src")),
        timeout=40,
    )


def test_approval_precedes_discovery_and_worker(tmp_path):
    dest = tmp_path / "trial"
    result = cli("pilot", "--output", dest, "--approved-posts", "0")
    assert result.returncode and not dest.exists()
    result = cli("worker", "--output", dest, "--worker", "pilot", "diagnostics", "full_history")
    assert result.returncode and not dest.exists()


def test_offline_exports_and_refuses_overwrite(tmp_path):
    output = tmp_path / "experiment"
    result = cli("offline", "--suite", "verification", "--output", output)
    assert result.returncode == 0, result.stderr
    rows = [json.loads(s) for s in (output / "results.jsonl").read_text().splitlines()]
    with (output / "results.csv").open() as stream:
        assert [r["outcome"] for r in csv.DictReader(stream)] == [r["outcome"] for r in rows]
    assert len(rows) == 6 and all(r["total_tokens"] is None and (output / r["raw"]).is_file() for r in rows)
    assert all(
        r["metrics"]["attempts"] == [False, True] and r["scored"] for r in rows if r["strategy"] == "contract"
    )
    assert all(not r["scored"] for r in rows if r["strategy"] in ("basic", "gate"))
    assert cli("offline", "--suite", "verification", "--output", output).returncode


def test_symlink_and_stale_acceptance_cannot_score_success(tmp_path):
    spec = CATALOG["tasks"]["registry-stable"]
    work = tmp_path / "work"
    original = materialize(spec, work)
    output = work / "answer.txt"
    output.unlink()
    output.symlink_to(work / "old.txt")
    assert score(spec, work, original, tmp_path / "grader") == (False, "linked_submission")
    assert outcome(dict(status="completed", scored=True, evidence_current=False)) == "unverified"
