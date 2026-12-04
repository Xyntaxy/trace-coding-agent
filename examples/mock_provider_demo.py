"""Run with PYTHONPATH=src; no credentials or network access are required."""

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from trace_agent.llm import ModelFunction, ModelMessage, ModelToolCall, MockModelClient
from trace_agent.memory import MemoryService
from trace_agent.session import AgentSession
from trace_agent.tools import ToolRouter, ToolRuntime


def main() -> None:
    def tool(name: str, arguments: dict[str, str], call_id: str) -> ModelMessage:
        return ModelMessage(tool_calls=(
            ModelToolCall(call_id, ModelFunction(name, json.dumps(arguments))),
        ))

    with TemporaryDirectory(prefix="traceagent-mock-") as directory:
        workspace = Path(directory)
        client = MockModelClient([
            tool("write_file", {"path": "answer.py", "content": "answer = 42\n"}, "write-1"),
            ModelMessage(content="Done before verification."),
            tool("run_command", {
                "command": f'"{sys.executable}" -m compileall -q answer.py',
            }, "verify-1"),
            ModelMessage(content="answer.py created and syntax checked."),
        ])
        session = AgentSession(
            client, ToolRouter(ToolRuntime(workspace)), trace=lambda _: None,
            memory=MemoryService(workspace, trace=lambda _: None),
        )
        result = session.send("Create answer.py and check its syntax.")
        assert result.report.status == "completed"
        assert result.report.verification_status == "verified"
        assert len(client.calls) == 4
        print(json.dumps({
            "status": result.report.status,
            "model_calls": len(client.calls),
            "tool_calls": len(result.report.tool_executions),
            "changed_files": result.report.changed_files,
            "verification": result.report.verification_status,
            "check": "Python syntax compilation; no functional correctness claim",
        }, ensure_ascii=False))


if __name__ == "__main__":
    main()
