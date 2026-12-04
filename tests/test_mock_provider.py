import json
import sys

import httpx
from openai import OpenAI

from trace_agent.llm import (
    ModelFunction, ModelMessage, MockModelClient, ModelToolCall, ModelUsage, OpenAIModelClient,
)
from trace_agent.session import AgentSession
from trace_agent.tools import ToolRouter, ToolRuntime


def call(name: str, arguments: dict[str, str], call_id: str) -> ModelToolCall:
    return ModelToolCall(call_id, ModelFunction(name, json.dumps(arguments)))


def test_mock_provider_runs_real_tools_and_verification_gate(tmp_path):
    client = MockModelClient(
        [
            ModelMessage(tool_calls=(call("write_file", {"path": "app.py", "content": "print(1)\n"}, "write-1"),)),
            ModelMessage(content="Done."),
            ModelMessage(tool_calls=(call("run_command", {"command": f'"{sys.executable}" -m compileall -q app.py'}, "verify-1"),)),
            ModelMessage(content="Verified."),
        ]
    )
    session = AgentSession(client, ToolRouter(ToolRuntime(tmp_path)), trace=lambda _: None)

    result = session.send("Create app.py and verify it")

    assert result.answer == "Verified."
    assert result.report.verification_status == "verified"
    assert result.report.changed_files == ("app.py",)
    assert (tmp_path / "app.py").read_text() == "print(1)\n"
    assert any("verification required" in message.get("content", "").lower()
               for message in client.calls[2][0] if isinstance(message.get("content"), str))
    assert client.calls[1][0][-1]["tool_call_id"] == "write-1"


def test_exhausted_mock_script_is_reported_as_model_error(tmp_path):
    client = MockModelClient([])
    result = AgentSession(client, ToolRouter(ToolRuntime(tmp_path)), trace=lambda _: None).send("Inspect")

    assert result.failed
    assert result.report.status == "model_error"
    assert "mock model script exhausted" in result.answer


def test_mock_request_snapshots_are_isolated_and_cannot_rewind_script():
    messages = [{"role": "assistant", "tool_calls": [{"id": "original"}]}]
    tools = [{"function": {"name": "read_file"}}]
    client = MockModelClient([ModelMessage(content="first"), ModelMessage(content="second")])
    assert client.complete(messages, tools).content == "first"
    messages[0]["tool_calls"][0]["id"] = "modified"
    tools[0]["function"]["name"] = "modified"
    snapshot = client.calls
    snapshot[0][0][0]["tool_calls"][0]["id"] = "external modification"
    snapshot.clear()
    assert client.calls[0][0][0]["tool_calls"][0]["id"] == "original"
    assert client.calls[0][1][0]["function"]["name"] == "read_file"
    assert client.complete([], []).content == "second"


def test_scripted_failure_can_recover_in_next_turn(tmp_path):
    client = MockModelClient([RuntimeError("scripted failure"), ModelMessage(content="recovered")])
    session = AgentSession(client, ToolRouter(ToolRuntime(tmp_path)), trace=lambda _: None)
    assert session.send("first").report.status == "model_error"
    assert session.send("retry").answer == "recovered"
    assert len(client.calls) == 2


def test_openai_adapter_and_mock_have_same_wire_messages(monkeypatch):
    replies = [
        ModelMessage(tool_calls=(call("read_file", {"path": "app.py"}, "read-1"),)),
        ModelMessage(content="done"),
    ]
    captured = []

    def handler(request):
        captured.append(json.loads(request.content))
        reply = replies[len(captured) - 1]
        return httpx.Response(200, json={
            "id": "test-completion", "object": "chat.completion", "created": 0,
            "model": "test-model",
            "choices": [{"index": 0, "finish_reason": "stop", "message": reply.model_dump()}],
        })

    with httpx.Client(transport=httpx.MockTransport(handler)) as transport:
        with OpenAI(api_key="test-key", base_url="https://example.test/v1", http_client=transport) as sdk:
            monkeypatch.setattr("trace_agent.llm.OpenAI", lambda **kwargs: sdk)
            live = OpenAIModelClient("test-key", "test-model")
            mock = MockModelClient(replies)
            for expected in replies:
                actual = live.complete([], [])
                assert isinstance(actual, ModelMessage)
                assert actual == mock.complete([], []) == expected
                assert actual.model_dump() == expected.model_dump()
    assert len(captured) == 2
    assert captured[0]["model"] == "test-model"
    assert captured[0]["tool_choice"] == "auto"


def test_gateway_usage_survives_tool_loop_without_entering_messages(tmp_path, monkeypatch):
    requests = []
    usage = {"prompt_tokens": 37, "completion_tokens": 12, "total_tokens": 49}

    def handler(request):
        requests.append(json.loads(request.content))
        first = len(requests) == 1
        reply = (ModelMessage(tool_calls=(call("list_files", {}, "list-1"),)) if first
                 else ModelMessage(content="finished"))
        return httpx.Response(200, json={
            "id": "reply", "object": "chat.completion", "created": 0, "model": "test",
            "choices": [{"index": 0, "finish_reason": "tool_calls" if first else "stop",
                         "message": reply.model_dump()}],
            **({"usage": usage} if first else {}),
        })

    with httpx.Client(transport=httpx.MockTransport(handler)) as transport:
        with OpenAI(api_key="test-key", base_url="https://example.test/v1", http_client=transport) as sdk:
            monkeypatch.setattr("trace_agent.llm.OpenAI", lambda **kwargs: sdk)
            session = AgentSession(OpenAIModelClient("test-key", "test"), ToolRouter(ToolRuntime(tmp_path)))
            report = session.send("Inspect this directory").report
            assert report.to_dict()["model_usage"] == [usage, None]
            assert all("usage" not in m for m in requests[1]["messages"])
            assert session.send("Finish").report.to_dict()["model_usage"] == [None]


def test_model_error_preserves_usage_of_previous_step(tmp_path):
    client = MockModelClient([
        ModelMessage(tool_calls=(call("list_files", {}, "list-1"),), usage=ModelUsage(10, 5, 15)),
        RuntimeError("gateway timed out"),
    ])
    session = AgentSession(client, ToolRouter(ToolRuntime(tmp_path)))
    report = session.send("Inspect").report
    assert report.status == "model_error"
    assert report.to_dict()["model_usage"] == [
        {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}, None,
    ]
