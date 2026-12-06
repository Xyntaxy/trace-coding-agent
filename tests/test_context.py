import json
import sys

import pytest

from trace_agent.acceptance import TaskContract
from trace_agent.config import Settings
from trace_agent.context import ContextBudget, estimate
from trace_agent.llm import MockModelClient, ModelFunction, ModelMessage, ModelToolCall, ModelUsage
from trace_agent.memory import MemoryService
from trace_agent.session import AgentSession
from trace_agent.tools import ToolRouter, ToolRuntime


DONE = ModelMessage(content='Done')
SMALL = ContextBudget(window=6000, output=512, margin=128)


def call(id_, name, **args):
    return ModelToolCall(id_, ModelFunction(name, json.dumps(args)))


def group(*calls):
    return ModelMessage(tool_calls=calls)


def setup(root, script, budget=SMALL, **kwargs):
    return AgentSession(MockModelClient(script), ToolRouter(ToolRuntime(root)),
                        context_budget=budget, trace=lambda _: None, **kwargs)


def assert_wire(messages, schemas, manifest):
    pending = set()
    for message in messages:
        if message['role'] == 'tool':
            pending.remove(message['tool_call_id'])
            json.loads(message['content'])
        else:
            assert not pending
            pending = {item['id'] for item in message.get('tool_calls', [])}
            assert len(pending) == len(message.get('tool_calls', []))
    assert not pending
    size = 8 + estimate(schemas) + sum(estimate(m) for m in messages)
    assert size == sum(manifest['by_source'].values()) == manifest['estimated_input'] <= manifest['input_limit']


def test_pressure_drops_groups_atomically_and_keeps_recoverable_facts(tmp_path):
    for i in range(12):
        (tmp_path / f'{i}.txt').write_text('fact-'+str(i)+' 国家' * 800)
    script = [group(*(call(str(j), 'read_file', path=f'{j}.txt') for j in (i, i+1))) for i in range(0, 12, 2)]
    s = setup(tmp_path, script+[DONE], ContextBudget(8100, 500, 100))
    report = s.send('find facts', contract=TaskContract('read_only')).report
    assert report.acceptance['status'] == 'accepted'
    for (messages, schemas), step in zip(s.client.calls, report.context_steps, strict=True):
        assert_wire(messages, schemas, step)
        assert any(m.get('content') == 'find facts' for m in messages)
        assert any('read_only' in m.get('content', '') for m in messages)
    last = report.context_steps[-1]
    assert last['omitted_groups'] and last['history_ref'] in str(s.client.calls[-1][0])
    index = json.loads(s.observations.read(last['history_ref'], length=4000)['content'])
    assert index[0]['actions'] == ['read_file', 'read_file']
    assert 'fact-0' in s.observations.read(index[0]['ref'])['content']
    assert any(t['reason']=='budget_excerpt' for t in last['tool_views'])
    assert 'fact-0' in report.tool_executions[0].result['content']


def test_duplicate_read_uses_content_version_even_beyond_tool_prefix(tmp_path):
    (tmp_path/'a').write_text('x'*13000+'original')
    def read(i):
        return group(call(i, 'read_file', path='a'))

    s = setup(tmp_path, [read('one'), read('two'), DONE, read('three'), DONE], ContextBudget())
    r1 = s.send('inspect').report
    assert [v['reason'] for v in r1.context_steps[-1]['tool_views']] == ['repeated', 'full']
    ref = r1.tool_executions[0].result['observation_ref']
    assert r1.context_steps[-1]['tool_views'][0]['observation_ref'] == ref
    (tmp_path/'a').write_text('x'*13000+'edited')
    s.send('inspect new version')
    step = s.last_report.context_steps[-1]
    assert step['tool_views'][0]['sha256'] != step['tool_views'][-1]['sha256']
    assert 'original' in s.observations.read(ref, 13000)['content']
    assert 'edited' in s.observations.read(s.last_report.tool_executions[0].result['observation_ref'], 13000)['content']


def test_long_log_keeps_diagnostic_and_pages_are_exact_and_scoped(tmp_path):
    router = ToolRouter(ToolRuntime(tmp_path, max_output_chars=1200))
    (tmp_path/'fail.py').write_text("print('x' * 7000)\nprint('test_app.py:82: error invalid value')\nprint('y' * 6000)\nprint('1 failed')\nraise SystemExit(1)\n")
    result = router.runtime.run_command(f'"{sys.executable}" fail.py')
    assert result['exit_code'] == 1 and result['truncated']
    assert 'test_app.py:82' in result['stdout'] and result['stdout'].endswith('1 failed\n')
    ref = result['observation_ref']
    pages = []
    offset = 0
    while offset is not None:
        page = json.loads(router.execute('read_observation', json.dumps(dict(ref=ref, offset=offset))))['result']
        pages.append(page['content'])
        offset = page['next_offset']
    assert len(''.join(pages).encode()) == result['original_bytes']
    assert 'y'*6000 in json.loads(''.join(pages))['stdout']
    other = ToolRouter(ToolRuntime(tmp_path))
    for args in [dict(ref=ref), dict(ref='../a'), dict(ref=ref, offset=-1)]:
        assert not json.loads(other.execute('read_observation', json.dumps(args)))['ok']
    assert not json.loads(router.execute('read_observation', json.dumps(dict(ref=ref, length=4001))))['ok']


def test_repair_under_pressure_retains_failure_and_evidence(tmp_path):
    (tmp_path/'a.py').write_text('x=0')
    (tmp_path/'noise').write_text('lots of output '*800)
    (tmp_path/'test_a.py').write_text('from a import x\ndef test_value(): assert x == 2\n')
    def write(x):
        return group(call('write', 'write_file', path='a.py', content=f'x={x}'))

    read = group(call('read', 'read_file', path='noise'))
    run = group(call('verify', 'run_command', command='python -m compileall -q a.py'))
    contract = TaskContract('code', ('a.py',), ('test_a.py::test_value',))
    s = setup(tmp_path, [write(1), run, DONE, read, read, write(2), DONE], ContextBudget(10000, 600, 200))
    report = s.send('repair a.py', contract=contract).report
    assert report.status == 'completed' and [a['passed'] for a in report.acceptance['attempts']] == [False, True]
    before = s.client.calls[-1][0]
    state = json.loads(next(m['content'][15:] for m in before if m.get('content', '').startswith('Runtime state: ')))
    assert state['pending'] == ['a.py'] and any(not e['valid'] for e in state['evidence'])
    assert '1 failed' in state['last_feedback'] and state['attempts_used']==1
    assert any(contract.describe() in m.get('content', '') for m in before)
    assert any(v['reason'] != 'full' for v in report.context_steps[-1]['tool_views'])


def test_budget_stop_precedes_provider_and_contract_stays_pending(tmp_path):
    s = setup(tmp_path, [DONE])
    contract = TaskContract('read_only')
    report = s.send('中文'*5000, contract=contract).report
    assert report.status == 'context_budget_exceeded' and report.steps == 0
    assert not s.client.calls and not report.model_usage and not report.context_steps[0]['sent']
    assert report.acceptance['status'] == 'pending' and not report.acceptance['attempts']
    assert s.send('继续').report.status == 'context_budget_exceeded'  # original caller goal survives
    assert not s.client.calls


def test_memory_admission_preserves_rank_and_expires_previous_injection(tmp_path):
    from test_agent import RecordingMemory, MemoryItem

    class Item(MemoryItem):
        def __init__(self, text):
            self.text = text

        def as_context(self):
            return self.text

    class Recall(RecordingMemory):
        def retrieve(self, task):
            return [Item('huge'*3000), Item('project convention'), Item('test location')] if task=='first' else []

    s = setup(tmp_path, [DONE, DONE], memory=Recall())
    report = s.send('first').report
    assert report.context_steps[0]['retrieved']==3 and report.context_steps[0]['injected']==[1, 2]
    assert 'hugehuge' not in str(s.client.calls[0]) and 'project convention' in str(s.client.calls[0])
    s.send('second')
    assert 'project convention' not in str(s.client.calls[1])
    assert 'project convention' not in json.dumps(report.context_steps)


def test_cancel_closes_group_without_executing_other_requests(tmp_path):
    first = group(call('a','list_files'), call('b','write_file',path='never', content='never'))
    s = setup(tmp_path, [first, DONE])
    execute = s.router.execute
    def cancel(name, args):
        s.request_cancel()
        return execute(name, args)
    s.router.execute = cancel
    assert s.send('inspect').report.status == 'cancelled'
    assert not (tmp_path/'never').exists()
    report = s.send('continue').report
    messages, schemas = s.client.calls[-1]
    assert_wire(messages, schemas, report.context_steps[0])
    assert 'Cancelled before execution' in next(m['content'] for m in messages if m.get('tool_call_id')=='b')


def test_malformed_group_stops_before_next_provider_request(tmp_path):
    s = setup(tmp_path, [DONE])
    s.messages.append(dict(role='tool', tool_call_id='lost', content='{}'))
    result = s.send('inspect')
    assert result.failed and result.report.status=='context_protocol_error'
    assert not s.client.calls and not result.report.context_steps[0]['sent']


@pytest.mark.parametrize('window', [6500, 12000])
def test_usage_reconciliation_and_unknown_tokenizer(tmp_path, window):
    task = '检查函數 🐍 def f(): return {"a": 2}\\n'
    s = setup(tmp_path, [ModelMessage(content='done', usage=ModelUsage(40, 3, 43)), DONE], ContextBudget(window, 800, 100))
    report = s.send(task).report
    step=report.context_steps[0]
    assert_wire(*s.client.calls[0], step)
    assert step['budget']['window']==window and step['actual_minus_estimate']==40-step['estimated_input']
    assert step['by_source']['task'] >= len(task.encode()) > len(task)
    assert s.send('again').report.context_steps[0]['actual_prompt_tokens'] is None


def test_settings_forward_output_cap_to_chat_request(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from trace_agent.bootstrap import create_session
    captured = {}
    def create(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='done',tool_calls=[]))], usage=None)
    fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr('trace_agent.llm.OpenAI', lambda **kwargs: fake)
    for k,v in dict(OPENAI_API_KEY='test',OPENAI_MODEL='test',TRACE_CONTEXT_WINDOW='8000',
                    TRACE_MAX_OUTPUT_TOKENS='700',TRACE_CONTEXT_MARGIN='150').items():
        monkeypatch.setenv(k, v)
    s = create_session(tmp_path, memory_mode='off',trace=lambda _:None)
    assert s.send('inspect').report.context_steps[0]['input_limit']==7150
    assert captured['max_completion_tokens']==700
    monkeypatch.setenv('TRACE_MAX_OUTPUT_TOKENS','8000')
    with pytest.raises(ValueError, match='context window'):
        Settings.from_env(tmp_path)


def test_long_multiturn_history_is_bounded_without_mutating_the_ledger(tmp_path):
    s = setup(tmp_path, [ModelMessage(content='old answer '+'词'*300)]*16)
    for i in range(16):
        report = s.send(f'question {i}').report
    assert len(s.history()) == 33
    messages, schemas = s.client.calls[-1]
    step=report.context_steps[0]
    assert_wire(messages,schemas,step)
    assert messages[-1]['content']=='question 15' and len(messages)<len(s.history())
    assert step['omitted_groups'] and str(step['history_ref']) in str(messages)


def test_latest_command_failure_survives_noise_and_preserves_arguments(tmp_path):
    (tmp_path/'fail.py').write_text("print('p'*14000)\nprint('src/parser.py:64: error invalid input')\nraise SystemExit(1)\n")
    (tmp_path/'noise').write_text('noise-'*1700)
    command = f'"{sys.executable}" fail.py'
    s = setup(tmp_path, [group(call('bad','run_command',command=command)),
                          group(call('noise','read_file',path='noise')), DONE], ContextBudget(7500, 512, 128))
    report = s.send('inspect issue').report
    assert report.status=='completed'
    messages, schemas = s.client.calls[-1]
    assert_wire(messages, schemas, report.context_steps[-1])
    error = json.loads(next(m['content'] for m in messages if m.get('tool_call_id')=='bad'))
    assert error['result']['exit_code'] == 1 and 'src/parser.py:64' in error['result']['stdout']
    calls = [c for m in messages for c in m.get('tool_calls', [])]
    assert json.loads(next(c['function']['arguments'] for c in calls if c['id']=='bad')) == {'command': command}


def test_overflow_final_l0_without_episode_and_no_prompt_content_in_manifest(tmp_path):
    memory = MemoryService(tmp_path, trace=lambda _: None)
    s = setup(tmp_path, [DONE], memory=memory)
    report = s.send('private-fixture-value'*500).report
    assert report.status=='context_budget_exceeded'
    assert 'private-fixture-value' not in json.dumps(report.context_steps)
    assert not memory.retrieve('private-fixture-value')


def test_search_long_line_and_full_excerpt_recoverable(tmp_path):
    path = tmp_path/'long.py'
    path.write_text('needle'+'x'*600+'TAIL')
    runtime = ToolRuntime(tmp_path)
    result = runtime.search_code('needle')
    assert result['truncated'] and result['matches'][0]['line']==1
    assert 'TAIL' not in result['matches'][0]['text']
    assert 'TAIL' in runtime.observations.read(result['observation_ref'])['content']


def test_model_can_follow_a_historical_reference_after_source_changes(tmp_path):
    (tmp_path/'a').write_text('x'*13000+'first-version')
    s = setup(tmp_path, [group(call('one', 'read_file', path='a')), DONE, DONE], ContextBudget())
    previous = s.send('inspect').report
    ref = previous.tool_executions[0].result['observation_ref']
    (tmp_path/'a').write_text('updated')
    s.client = MockModelClient([group(call('page', 'read_observation', ref=ref, offset=13000, length=100)), DONE])
    report = s.send('check historical value', contract=TaskContract('read_only')).report
    assert report.acceptance['status'] == 'accepted'
    wire_page = json.loads(s.client.calls[-1][0][-1]['content'])['result']
    assert 'first-version' in wire_page['content'] and wire_page['next_offset'] is None
    assert (tmp_path/'a').read_text() == 'updated'


def test_context_archive_write_failure_is_a_local_stop(tmp_path, monkeypatch):
    (tmp_path/'a').write_text('x'*9000)
    s = setup(tmp_path, [group(call('big', 'read_file', path='a')), DONE])
    def no_space(_text):
        raise OSError('private fixture detail')
    monkeypatch.setattr(s.observations, 'save', no_space)
    report = s.send('inspect').report
    assert report.status == 'context_storage_error' and len(s.client.calls) == 1
    assert not report.context_steps[-1]['sent'] and 'private fixture' not in report.error


def test_output_length_stop_preserves_usage_without_executing_partial_tool(tmp_path, monkeypatch):
    import httpx
    from openai import OpenAI
    from trace_agent.llm import OpenAIModelClient

    def handler(request):
        reply = group(call('partial', 'write_file', path='unexpected', content='x'))
        return httpx.Response(200, json={
            'id': 'fixture', 'object': 'chat.completion', 'created': 0, 'model': 'test',
            'choices': [{'index': 0, 'finish_reason': 'length', 'message': reply.model_dump()}],
            'usage': {'prompt_tokens': 45, 'completion_tokens': 8, 'total_tokens': 53},
        })

    with httpx.Client(transport=httpx.MockTransport(handler)) as transport:
        with OpenAI(api_key='test', base_url='https://offline.invalid', http_client=transport) as sdk:
            monkeypatch.setattr('trace_agent.llm.OpenAI', lambda **kwargs: sdk)
            s = AgentSession(OpenAIModelClient('test', 'test'), ToolRouter(ToolRuntime(tmp_path)))
            result = s.send('inspect', contract=TaskContract('read_only'))
    assert result.failed and result.report.status == 'model_output_limit'
    assert result.report.model_usage[0].total_tokens == 53
    assert not result.report.acceptance['attempts'] and not result.report.tool_executions
    assert result.report.context_steps[0]['finish_reason'] == 'length'
    assert not (tmp_path/'unexpected').exists()


def test_oversize_sqlite_recall_keeps_evidence_and_paged_text(tmp_path):
    from test_memory import build_verified_task
    from dataclasses import replace

    memory = MemoryService(tmp_path, trace=lambda _: None)
    task_id = build_verified_task(memory)
    node, = memory.store.task_nodes(task_id, 'L3')
    memory.store.put_node(replace(node, content='project convention ' * 1800 + 'specific final detail'))
    session = setup(tmp_path, [DONE], memory=memory)
    report = session.send('project convention').report
    step, = report.context_steps
    messages, schemas = session.client.calls[0]
    assert_wire(messages, schemas, step)
    view = next(v for v in step['memory_views'] if v['node_id'] == node.node_id)
    assert view['view'] == 'excerpt' and view['rank'] in step['injected']
    assert 0 < view['visible_estimate'] < view['full_estimate']
    assert view['source_ids'] and all(memory.store.get_node(source).layer == 'L0' for source in view['source_ids'])
    assert view['observation_ref'] in str(messages)
    text = report.retrieved_memories[view['rank']]
    page = session.observations.read(view['observation_ref'], offset=len(text)-200)
    assert 'specific final detail' in page['content']
    assert 'specific final detail' not in json.dumps(step)


def test_single_line_compiler_log_keeps_location_and_reason(tmp_path):
    from trace_agent.observations import excerpt
    line = 'progress ' * 1600 + 'src/parser.py:248: error expected int' + ' verbose' * 1800
    view = excerpt(line, 600)
    assert 'src/parser.py:248: error expected int' in view
    assert len(view) <= 600


def test_gateway_error_cannot_persist_configured_key(tmp_path, monkeypatch):
    from trace_agent.llm import OpenAIModelClient
    from types import SimpleNamespace
    key = 'fixture-' + 'sensitive-value'

    def reject(**kwargs):
        raise ValueError('gateway rejected supplied credential ' + key)

    monkeypatch.setattr('trace_agent.llm.OpenAI', lambda **kwargs: SimpleNamespace(
        api_key=key, chat=SimpleNamespace(completions=SimpleNamespace(create=reject))))
    logs = []
    memory = MemoryService(tmp_path, trace=logs.append)
    s = AgentSession(OpenAIModelClient(key, 'fixture'), ToolRouter(ToolRuntime(tmp_path)), memory=memory, trace=logs.append)
    report = s.send('inspect').report
    assert report.status == 'model_error'
    for output in (report.to_json(), str(s.history()), str(logs)):
        assert key not in output
    assert key.encode() not in memory.store.path.read_bytes()
