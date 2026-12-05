"""Offline request accounting. Run against either installation with PYTHONPATH=src."""
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from trace_agent import AgentSession, TaskContract
from trace_agent.llm import MockModelClient, ModelFunction, ModelMessage, ModelToolCall
from trace_agent.tools import ToolRouter, ToolRuntime


def size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()) + 4


def replay(root, repair, client_type):
    root.mkdir()
    (root / 'source.txt').write_text(''.join(f'line {i}: interesting fact about the module\n' for i in range(175)))
    (root / 'value.txt').write_text('0')
    (root / 'check.py').write_text('import json\nfrom pathlib import Path\nprint(json.dumps({"checks":{"value":Path("value.txt").read_text()=="2"}}))\n')
    task = 'Fix value.txt and pass the named value check.' if repair else 'Inspect the module and report findings.'
    contract = (TaskContract('code', ('value.txt',), check_argv=(sys.executable, 'check.py'), required_checks=('value',))
                if repair else TaskContract('read_only'))
    responses = []

    def call(name, **arguments):
        item = ModelToolCall(str(len(responses)), ModelFunction(name, json.dumps(arguments)))
        responses.append(ModelMessage(tool_calls=(item,)))

    if repair:
        call('write_file', path='value.txt', content='1')
        responses.append(ModelMessage(content='Check now.'))
    for i in range(12):
        if i % 3 == 1:
            call('search_code', query='interesting', max_results=40)
        else:
            call('read_file', path='source.txt')
    if repair:
        call('write_file', path='value.txt', content='2')
    responses.append(ModelMessage(content='Finished.'))
    client = client_type(responses)
    session = AgentSession(client, ToolRouter(ToolRuntime(root)), trace=lambda _: None)
    report = session.send(task, contract=contract).report
    extra = {step: [('system', '"value": false')] for step in range(3, len(responses)+1)} if repair else {}
    return measure(client, [report], contract, [task], (root/'value.txt').read_text() == ('2' if repair else '0'), extra)


def long_session(root, client_type):
    root.mkdir()
    tasks = [f'Inspect log {i} and locate its diagnostic.' for i in range(12)]
    script = []
    for i in range(len(tasks)):
        path = f'build-{i}.log'
        (root/path).write_text(f'building part {i}\n'*670 + f'compiler.py:{30+i}: error unresolved name\n')
        arguments = json.dumps({'path': path})
        script.extend([ModelMessage(tool_calls=(ModelToolCall(str(i), ModelFunction('read_file', arguments)),)),
                       ModelMessage(content=f'Observed diagnostic in log {i}.')])
    client = client_type(script)
    session = AgentSession(client, ToolRouter(ToolRuntime(root)), trace=lambda _: None)
    contract = TaskContract('read_only')
    baseline = {p.name: p.read_bytes() for p in root.iterdir()}
    reports = [session.send(task, contract=contract).report for task in tasks]
    extra = {2*(i+1): [('tool', f'compiler.py:{30+i}: error unresolved name')] for i in range(len(tasks))}
    return measure(client, reports, contract, tasks, baseline == {p.name: p.read_bytes() for p in root.iterdir()}, extra)


def versions(root, client_type):
    root.mkdir()
    path = root / 'parser.py'
    tasks = ['Inspect the initial parser.', 'Inspect the updated parser.']
    script = []
    for i in range(2):
        action = ModelToolCall(f'read-{i}', ModelFunction('read_file', json.dumps({'path': path.name})))
        script.extend([ModelMessage(tool_calls=(action,)), ModelMessage(content='Inspected.')])
    client = client_type(script)
    session = AgentSession(client, ToolRouter(ToolRuntime(root)), trace=lambda _: None)
    contract = TaskContract('read_only')
    reports, extra = [], {}
    for i, task in enumerate(tasks):
        version = f'VERSION = {i}'
        source = '# parser source line\n'*500 + version
        path.write_text(source)
        reports.append(session.send(task, contract=contract).report)
        extra[2*(i+1)] = [('tool', version)]
    return measure(client, reports, contract, tasks, path.read_text() == source, extra)


class FixedWindowClient(MockModelClient):
    """Baseline transport with the system instruction and the eight newest whole groups."""

    def complete(self, messages, tools):
        groups = []
        for message in messages[1:]:
            if message['role'] == 'tool':
                groups[-1].append(message)
            else:
                groups.append([message])
        tail = [message for group in groups[-8:] for message in group]
        return super().complete([messages[0], *tail], tools)


def measure(client, reports, contract, tasks, independent, extra_facts):
    totals = []
    raw_bytes = duplicate_bytes = 0
    protocol = goals = True
    facts = []
    for task, report in zip(tasks, reports, strict=True):
        for _ in range(report.steps):
            expected = [('user', task), ('system', contract.describe())]
            expected.extend(extra_facts.get(len(facts)+1, ()))
            facts.append(expected)
    retained = opportunities = 0
    request_facts = []
    for (messages, schemas), expected in zip(client.calls, facts, strict=True):
        totals.append(8 + size(schemas) + sum(map(size, messages)))
        seen, pending = set(), set()
        for m in messages:
            if m['role'] == 'tool':
                protocol &= m['tool_call_id'] in pending
                pending.discard(m['tool_call_id'])
                n = len(m['content'].encode())
                raw_bytes += n
                if m['content'] in seen:
                    duplicate_bytes += n
                seen.add(m['content'])
            else:
                protocol &= not pending
                calls = m.get('tool_calls', [])
                pending = {c['id'] for c in calls}
                protocol &= len(pending) == len(calls)
        protocol &= not pending
        present = [any(m['role'] == role and fact in (m.get('content') or '') for m in messages)
                   for role, fact in expected]
        request_facts.append(present)
        goals &= all(present[:2])
        retained += sum(present)
        opportunities += len(expected)
    raw = [e.result for report in reports for e in report.tool_executions]
    last = reports[-1]
    return dict(requests=len(totals), tool_calls=len(raw), input_estimates=totals, request_facts=request_facts, peak=max(totals), cumulative=sum(totals), tool_bytes=raw_bytes,
                repeated_tool_bytes=duplicate_bytes, protocol=protocol, goal_and_contract=goals,
                raw_results_sha256=hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest(),
                attempts=[a['passed'] for report in reports for a in report.acceptance['attempts']], status=last.status,
                acceptance=last.acceptance['status'], independent=independent,
                last_by_source=last.context_steps[-1]['by_source'] if hasattr(last, 'context_steps') else None,
                facts_retained=retained, facts_expected=opportunities, fact_retention=retained/opportunities,
                over_input_limit=sum(n > 30464 for n in totals))


def collect(client_type=MockModelClient):
    with TemporaryDirectory() as directory:
        root = Path(directory)
        results = {}
        for name, fn, args in [('inspect', replay, (False,)), ('repair', replay, (True,)),
                               ('history', long_session, ()), ('versions', versions, ())]:
            start = time.monotonic()
            results[name] = fn(root/name, *args, client_type)
            results[name]['elapsed_ms'] = round(1000*(time.monotonic()-start), 2)
        return results


def compare():
    # Import the committed Python package from a temporary zip. No Git checkout or index changes.
    with TemporaryDirectory() as directory:
        package = Path(directory) / 'baseline.zip'
        root = Path(__file__).resolve().parents[1]
        with package.open('wb') as output:
            subprocess.run(['git', 'archive', '--format=zip', '50724c8', 'src/trace_agent'],
                           cwd=root, stdout=output, check=True)
        env = dict(os.environ, PYTHONPATH=str(package)+'/src', PYTHONDONTWRITEBYTECODE='1')
        before = json.loads(subprocess.check_output([sys.executable, __file__], env=env))
        fixed = json.loads(subprocess.check_output([sys.executable, __file__, '--fixed-window'], env=env))
    after = collect()
    for key in before:
        for invariant in ('requests', 'raw_results_sha256', 'attempts', 'status', 'acceptance'):
            if not before[key][invariant] == fixed[key][invariant] == after[key][invariant]:
                raise ValueError(f'{key}: mismatch in {invariant}')
        for invariant in ('goal_and_contract', 'protocol', 'independent'):
            if not before[key][invariant] or not after[key][invariant]:
                raise ValueError(f'{key}: failed {invariant}')
        if after[key]['facts_retained'] != after[key]['facts_expected'] or after[key]['over_input_limit']:
            raise ValueError(f'{key}: current policy lost a required fact or exceeded the budget')
        if not fixed[key]['protocol'] or not fixed[key]['independent']:
            raise ValueError(f'{key}: fixed-window control failed')
    return {'baseline_50724c8': before, 'fixed_window_8': fixed, 'current': after}


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compare', action='store_true', help='compare the committed baseline and current implementation')
    parser.add_argument('--fixed-window', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    result = compare() if args.compare else collect(FixedWindowClient if args.fixed_window else MockModelClient)
    print(json.dumps(result, indent=2))
