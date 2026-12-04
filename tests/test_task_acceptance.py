import json
import sqlite3
import sys
from contextlib import closing

import pytest

from trace_agent import AgentSession, TaskContract
from trace_agent.llm import MockModelClient, ModelFunction, ModelMessage, ModelToolCall
from trace_agent.tools import ToolRouter, ToolRuntime


DONE = ModelMessage(content='Done')
NODE = 'test_app.py::test_value'


def tool(name, **arguments):
    return ModelMessage(tool_calls=(ModelToolCall(name, ModelFunction(name, json.dumps(arguments))),))


def write(value, path='app.py'):
    return tool('write_file', path=path, content=value)


def agent(workspace, *messages, steps=None):
    return AgentSession(MockModelClient(list(messages)), ToolRouter(ToolRuntime(workspace)),
                        max_steps=steps or len(messages), trace=lambda _: None)


def code(**settings):
    return TaskContract('code', ('app.py',), (NODE,), **settings)


def fixture(root):
    (root / 'app.py').write_text('x = 0\n')
    (root / 'test_app.py').write_text('from app import x\ndef test_value(): assert x == 2\n')


@pytest.mark.parametrize('command,test', [
    ('python -m pytest --version', 'def test_x(): assert False'),
    ('python -m pytest -q --collect-only', 'def test_x(): assert False'),
    ('python -m pytest -q', 'import pytest\ndef test_x(): pytest.skip()'),
    ('python -m pytest -q', 'x = 1'),
    ('python -m pytest -q || true', 'def test_x(): assert False'),
    ('echo pytest', 'def test_x(): assert False'),
    ('true', 'def test_x(): assert False'),
])
def test_open_gate_rejects_empty_or_irrelevant_success(tmp_path, command, test):
    (tmp_path / 'test_app.py').write_text(test + '\n')
    s = agent(tmp_path, write('x = 1'), tool('run_command', command=command), DONE)
    report = s.send('edit').report
    assert report.status == 'step_limit'
    assert not report.verification_evidence
    assert report.acceptance['status'] == 'unspecified'


def test_contract_retries_failed_behavior_after_successful_syntax(tmp_path):
    fixture(tmp_path)
    s = agent(tmp_path, write('x = 1'), tool('run_command', command='python -m compileall -q app.py'),
              DONE, write('x = 2'), DONE)
    report = s.send('fix', contract=code()).report
    assert report.status == 'completed'
    assert report.acceptance['status'] == 'accepted'
    first, second = report.acceptance['attempts']
    assert first['exit_code'] == 1 and not first['valid']
    assert '1 failed' in s.client.calls[3][0][-1]['content']
    assert second['valid'] and second['exit_code'] == 0
    assert second['step'] == 5 and second['cwd'] == str(tmp_path)
    assert second['fingerprint'] != first['fingerprint']
    assert report.verification_evidence[-1]['scope'] == 'task_acceptance'


@pytest.mark.parametrize('body', ['def test_other(): pass', 'import pytest\ndef test_value(): pytest.skip()'])
def test_required_node_must_run_and_pass(tmp_path, body):
    (tmp_path / 'test_app.py').write_text(body+'\n')
    report = agent(tmp_path, write('x = 1'), DONE).send('fix', contract=code(max_attempts=1)).report
    assert report.status == 'acceptance_failed'
    assert not report.acceptance['attempts'][0]['passed']


def test_unrelated_pass_cannot_replace_caller_tests(tmp_path):
    fixture(tmp_path)
    (tmp_path / 'test_other.py').write_text('def test_other(): pass\n')
    s = agent(tmp_path, write('x = 1'), tool('run_command', command='python -m pytest -q test_other.py'), DONE)
    report = s.send('fix', contract=code(max_attempts=1)).report
    assert report.tool_executions[1].result['exit_code'] == 0
    assert report.acceptance['attempts'][0]['exit_code'] == 1
    assert report.status == 'acceptance_failed'


@pytest.mark.parametrize('name', ['test_app.py', 'pytest.ini'])
def test_acceptance_inputs_protected_against_file_and_command_edits(tmp_path, name):
    fixture(tmp_path)
    s = agent(tmp_path, write('x = 2'), write('changed', name),
              tool('run_command', command=f'''python -c "from pathlib import Path; Path('{name}').write_text('changed')"'''), DONE)
    report = s.send('fix', contract=code(max_attempts=1)).report
    assert not report.tool_executions[1].ok
    assert report.tool_executions[2].result['exit_code'] == 0
    assert report.status == 'acceptance_failed'
    assert name in report.acceptance['reason'] and report.acceptance['attempts'][0]['command'] == []


def test_contract_continues_after_step_limit_and_external_edit(tmp_path):
    fixture(tmp_path)
    s = agent(tmp_path, write('x = 2'), DONE, steps=1)
    report = s.send('fix', contract=code(max_attempts=1)).report
    assert (report.status, report.acceptance['status']) == ('step_limit', 'pending')
    (tmp_path / 'test_app.py').write_text('def test_value(): pass\n')
    resumed = s.send('finish').report
    assert resumed.status == 'acceptance_failed'
    assert resumed.acceptance['goal'] == 'fix'
    assert resumed.acceptance['attempts'][0]['turn'] == 2
    assert s.send('again').steps == 0


def test_read_only_finishes_without_running_tests_or_writing(tmp_path):
    s = agent(tmp_path, write('x = 1'), tool('run_command', command='echo edit'), DONE)
    report = s.send('analyse', contract=TaskContract('read_only')).report
    assert report.acceptance['status'] == 'accepted'
    assert all(not t.ok for t in report.tool_executions)
    assert not (tmp_path / 'app.py').exists()
    assert report.acceptance['attempts'][0]['command'] == []


@pytest.mark.parametrize('script,expected', [
    ("import json; from pathlib import Path; print(json.dumps({'checks': {'heading': Path('notes.md').read_text().startswith('# ')}}))", True),
    ("print('OK')", False), ("print('{\"checks\":{\"other\":true}}')", False),
])
def test_documentation_uses_named_external_check(tmp_path, script, expected):
    contract = TaskContract('documentation', ('notes.md',), check_argv=(sys.executable, '-c', script),
                            required_checks=('heading',), max_attempts=1)
    report = agent(tmp_path, write('# Title', 'notes.md'), DONE).send('document', contract=contract).report
    assert report.acceptance['attempts'][0]['passed'] is expected
    assert (report.status == 'completed') is expected


def test_acceptance_timeout_is_not_a_pass(tmp_path):
    contract = TaskContract('documentation', ('notes.md',), check_argv=(sys.executable, '-c', 'import time; time.sleep(2)'),
                            required_checks=('heading',), timeout=0.1, max_attempts=1)
    report = agent(tmp_path, write('text', 'notes.md'), DONE).send('doc', contract=contract).report
    record = report.acceptance['attempts'][0]
    assert report.status == 'acceptance_failed'
    assert record['timed_out'] and record['exit_code'] is None and not record['valid']


def test_external_edit_during_final_inference_invalidates_all_workspace_evidence(tmp_path):
    fixture(tmp_path)
    s = agent(tmp_path, write('x = 2'), tool('run_command', command='python -m pytest -q'), DONE)
    complete = s.client.complete

    def edit_before_final(messages, tools):
        reply = complete(messages, tools)
        if reply == DONE:
            (tmp_path / 'pytest.ini').write_text('[pytest]\n')
        return reply

    s.client.complete = edit_before_final
    report = s.send('edit').report
    assert report.status == 'step_limit'
    assert not report.verification_evidence
    assert s.runtime.pending_files == {'app.py', 'pytest.ini'}


def test_scope_or_missing_second_assertion_cannot_pass_multiple_file_repair(tmp_path):
    fixture(tmp_path)
    (tmp_path / 'test_app.py').write_text('from app import x\nfrom lib import y\n'
        'def test_value(): assert x == 2\ndef test_other(): assert y == 3\n')
    contract = TaskContract('code', ('app.py', 'lib.py'), (NODE, 'test_app.py::test_other'), max_attempts=1)
    s = agent(tmp_path, write('x = 2'), write('y = 0', 'lib.py'),
              tool('run_command', command='python -m pytest -q test_app.py::test_value'), DONE)
    report = s.send('repair both', contract=contract).report
    assert report.status == 'acceptance_failed' and '1 failed, 1 passed' in report.acceptance['reason']


def test_fresh_checker_ignores_same_timestamp_bytecode(tmp_path):
    import os
    import py_compile

    fixture(tmp_path)
    source = tmp_path / 'app.py'
    timestamp = source.stat().st_mtime_ns
    py_compile.compile(str(source), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
    source.write_text('x = 2\n')
    os.utime(source, ns=(timestamp, timestamp))
    assert code().run(tmp_path)['passed']


def test_same_contract_cannot_rebaseline_protected_files_on_resume(tmp_path):
    fixture(tmp_path)
    s = agent(tmp_path, write('x = 1'), DONE, steps=1)
    contract = code(max_attempts=1)
    assert s.send('fix', contract=contract).stopped_by_limit
    (tmp_path / 'test_app.py').write_text('def test_value(): pass\n')
    assert s.send('continue', contract=contract).report.status == 'acceptance_failed'


def test_failed_contract_persists_evidence_without_promoting_false_knowledge(tmp_path):
    from trace_agent.memory import MemoryService

    fixture(tmp_path)
    s = agent(tmp_path, write('x = 0'), tool('run_command', command='echo pytest'), DONE)
    s.memory = MemoryService(tmp_path, trace=lambda _: None)
    report = s.send('fix', contract=code(max_attempts=1)).report
    with closing(sqlite3.connect(s.memory.store.path)) as db:
        task_id, status = db.execute('SELECT task_id, status FROM tasks').fetchone()
    nodes = s.memory.store.task_nodes(task_id, 'L0')
    assert status == report.status == 'acceptance_failed'
    final = next(n for n in nodes if n.node_type == 'final_answer')
    assert final.metadata['acceptance']['attempts'][0]['exit_code'] == 1
    assert not s.memory.store.task_nodes(task_id, 'L3')


def test_open_memory_does_not_promote_echo_as_verification(tmp_path):
    from trace_agent.memory import MemoryService

    s = agent(tmp_path, write('x=0'), tool('run_command', command='echo pytest'), DONE)
    s.memory = MemoryService(tmp_path, trace=lambda _: None)
    assert s.send('change').report.status == 'step_limit'
    with closing(sqlite3.connect(s.memory.store.path)) as db:
        assert db.execute("SELECT count(*) FROM edges WHERE relation='VERIFIES'").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM nodes WHERE layer='L3'").fetchone()[0] == 0


def test_cli_accepts_contract_file(tmp_path, monkeypatch):
    from trace_agent import cli

    fixture(tmp_path)
    path = tmp_path / 'criteria.json'
    path.write_text(json.dumps(dict(kind='code', allowed_files=['app.py'], pytest_nodes=[NODE])))
    s = agent(tmp_path, write('x = 2'), DONE)
    monkeypatch.setattr(sys, 'argv', ['trace-agent', 'fix', '--contract', str(path)])
    monkeypatch.setattr(cli, 'create_session', lambda *args: s)
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    assert exit_info.value.code == 0
    assert s.last_report.acceptance['status'] == 'accepted'


def test_change_before_report_prevents_successful_finalization(tmp_path):
    fixture(tmp_path)
    s = agent(tmp_path, write('x = 2'), DONE)
    def external_edit(event):
        if event.startswith('[FINAL]'):
            (tmp_path / 'app.py').write_text('x = -1\n')
    s.trace = external_edit
    result = s.send('fix', contract=code())
    assert result.failed and result.report.status == 'verification_invalidated'
    assert result.report.acceptance['status'] == 'pending'
    assert not result.report.acceptance['attempts'][-1]['valid']
    assert not result.report.verification_evidence


def test_command_timeout_preserves_structured_observation(tmp_path):
    (tmp_path / 'test_slow.py').write_text('import time\ndef test_slow(): time.sleep(2)\n')
    s = agent(tmp_path, write('x=2'), tool('run_command', command='python -m pytest -q'), DONE)
    s.router.runtime.command_timeout = 0.1
    report = s.send('edit').report
    event = report.tool_executions[1]
    assert not event.ok and event.result['timed_out']
    assert event.result['cwd'] == str(tmp_path) and event.result['exit_code'] is None
    assert report.status == 'step_limit' and report.verification_status == 'failed'
