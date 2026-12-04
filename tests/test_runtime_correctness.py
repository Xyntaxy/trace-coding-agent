import json
import sys
import threading

import pytest

from trace_agent.llm import MockModelClient, ModelFunction, ModelMessage, ModelToolCall
from trace_agent.session import AgentSession
from trace_agent.tools import ToolRouter, ToolRuntime


def call(name, args, index):
    return ModelMessage(tool_calls=(ModelToolCall(str(index), ModelFunction(name, json.dumps(args))),))


def session(tmp_path, responses, max_steps=12):
    return AgentSession(MockModelClient(responses), ToolRouter(ToolRuntime(tmp_path)),
                        trace=lambda _: None, max_steps=max_steps)


def verify(path):
    return call("run_command", {"command": f'"{sys.executable}" -m compileall -q {path}'}, 9)


def test_edit_after_verification_invalidates_evidence(tmp_path):
    agent = session(tmp_path, [call("write_file", {"path": "a.py", "content": "x=1\n"}, 1),
                               verify("a.py"),
                               call("write_file", {"path": "a.py", "content": "x=2\n"}, 2),
                               ModelMessage(content="finished"), ModelMessage(content="still unverified")], 4)
    report = agent.send("edit").report
    assert report.status == "step_limit"
    assert report.verification_status == "unverified"


def test_partial_verification_requires_coverage_and_recheck(tmp_path):
    agent = session(tmp_path, [call("write_file", {"path": "a.py", "content": "x=1\n"}, 1),
                               call("write_file", {"path": "b.py", "content": "y=1\n"}, 2),
                               verify("a.py"), ModelMessage(content="done"), verify("b.py"),
                               ModelMessage(content="done")])
    assert agent.send("two files").report.verification_status == "verified"
    assert any("verification required" in str(item).lower() for item in agent.client.calls[4][0])


def test_command_mutations_and_failure_never_clear_dirty_state(tmp_path):
    agent = session(tmp_path, [call("write_file", {"path": "a.py", "content": "x=1\n"}, 1),
                               call("run_command", {"command": f'"{sys.executable}" -c "from pathlib import Path; Path(\'a.py\').write_text(\'x=2\\n\')"'}, 2),
                               call("run_command", {"command": "echo pytest"}, 3),
                               ModelMessage(content="done")], 4)
    report = agent.send("edit").report
    assert report.verification_status == "unverified"
    assert report.status == "step_limit"


def test_delete_and_rename_through_command_invalidate_verified_files(tmp_path):
    agent = session(tmp_path, [call("write_file", {"path": "a.py", "content": "x=1\n"}, 1),
                               verify("a.py"),
                               call("run_command", {"command": f'"{sys.executable}" -c "from pathlib import Path; Path(\'a.py\').rename(\'b.py\')"'}, 2),
                               ModelMessage(content="done")], 4)
    assert agent.send("rename").report.verification_status == "unverified"


def test_unverified_state_survives_next_run_failure_and_success(tmp_path):
    agent = session(tmp_path, [call("write_file", {"path": "a.py", "content": "x=\n"}, 1),
                               ModelMessage(content="done"),
                               verify("a.py"), ModelMessage(content="done"),
                               call("write_file", {"path": "a.py", "content": "x=1\n"}, 3),
                               verify("a.py")], 2)
    assert agent.send("edit").report.verification_status == "unverified"
    assert agent.send("bad verification").report.verification_status == "failed"
    assert agent.send("retry").report.verification_status == "verified"


def test_same_workspace_separate_sessions_do_not_share_evidence(tmp_path):
    first = session(tmp_path, [call("write_file", {"path": "a.py", "content": "x=1\n"}, 1)], 1)
    assert first.send("write").report.verification_status == "unverified"
    second = session(tmp_path, [ModelMessage(content="other")])
    assert second.send("inspect").report.verification_status == "not_required"


def test_external_edit_invalidates_known_evidence_on_next_turn(tmp_path):
    agent = session(tmp_path, [call("write_file", {"path": "a.py", "content": "x=1\n"}, 1),
                               verify("a.py"), ModelMessage(content="verified"),
                               ModelMessage(content="still verified?")], 3)
    assert agent.send("write").report.verification_status == "verified"
    (tmp_path / "a.py").write_text("x=2\n")
    assert agent.send("check").report.verification_status == "unverified"
    assert agent.last_report.verification_evidence == ()


def test_partial_verification_across_turns_keeps_each_file_scope(tmp_path):
    agent = session(tmp_path, [call("write_file", {"path": "a.py", "content": "a=1\n"}, 1),
                               call("write_file", {"path": "b.py", "content": "b=1\n"}, 2),
                               verify("a.py"), verify("b.py"), ModelMessage(content="done")], 3)
    first = agent.send("edit").report
    assert first.verification_status == "partial"
    assert first.verification_evidence[0]["files"] == ["a.py"]
    second = agent.send("finish").report
    assert second.verification_status == "verified"
    assert second.changed_files == ()
    assert {p for evidence in second.verification_evidence for p in evidence["files"]} == {"a.py", "b.py"}


def test_ambiguous_targeted_test_cannot_verify_all_changed_files(tmp_path):
    (tmp_path / "test_app.py").write_text("def test_ok(): assert True\n")
    agent = session(tmp_path, [call("write_file", {"path": "a.py", "content": "a=1\n"}, 1),
                               call("run_command", {"command": f'"{sys.executable}" -m pytest -q test_app.py'}, 2),
                               ModelMessage(content="done")], 3)
    assert agent.send("change a").report.verification_status == "unverified"


def test_concurrent_send_on_one_session_is_rejected(tmp_path):
    started = threading.Event()
    release = threading.Event()

    class SlowClient:
        def complete(self, messages, tools):
            started.set()
            assert release.wait(5)
            return ModelMessage(content="done")

    agent = AgentSession(SlowClient(), ToolRouter(ToolRuntime(tmp_path)), trace=lambda _: None)
    worker = threading.Thread(target=lambda: agent.send("first"))
    worker.start()
    try:
        assert started.wait(5)
        with pytest.raises(RuntimeError, match="already has a running turn"):
            agent.send("second")
    finally:
        release.set()
        worker.join(5)
    assert agent.turn_count == 1
