"""Offline P0.4 paired retrieval and cross-session replay. Run from the repository root."""
import argparse
import hashlib
import importlib
import json
import re
import statistics
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

from trace_agent.acceptance import TaskContract
from trace_agent.llm import MockModelClient, ModelFunction, ModelMessage, ModelToolCall
from trace_agent.session import AgentSession
from trace_agent.tools import ToolRouter, ToolRuntime

BASE = '9036bb9'
K = 2
# A row is (id, path, version, content, code entity). Labels are fixed independently of retrieval.
ROWS = [
    ('current', 'core/rate.py', 'current', 'billing calculate location=core/rate.py', 'calculate'),
    ('old', 'core/rate.py', 'retired', 'billing calculate billing calculate location=core/retired.py', 'calculate'),
    ('similar', 'vendor/rate.py', 'vendor', 'billing calculate location=vendor/rate.py', 'calculate'),
    ('duplicate', 'core/rate.py', 'current', 'billing calculate location=core/rate.py', 'calculate'),
    ('symbol', 'codec/io.py', 'codec', 'wire implementation location=codec/io.py', 'decode_frame'),
    ('strong', 'tax.py', 'tax', ' '.join(['roundoff'] * 8) + ' location=tax.py', ''),
    ('weak', 'noise.py', 'other', 'roundoff location=noise.py', ''),
    ('foreign', 'foreign.py', 'foreign', 'islandneedle location=foreign.py', ''),
]
QUERIES = [('core/rate.py calculate', {'current', 'duplicate'}, 'core/rate.py'),
           ('decode_frame', {'symbol'}, 'codec/io.py'), ('roundoff', {'strong'}, 'tax.py'),
           ('islandneedle', set(), None)]
DATE = '2026-01-01T00:00:00+00:00'


def baseline(directory):
    archive = directory / 'baseline.zip'
    subprocess.run(['git', 'archive', '--format=zip', '-o', str(archive), BASE, 'src/trace_agent'], check=True)
    module = types.ModuleType('baseline_agent')
    module.__path__ = [str(archive) + '/src/trace_agent']
    sys.modules[module.__name__] = module


def seed(service, model, workspace, other, rows=ROWS, stale_ids=('old',)):
    files = {path: value for node, path, value, _, _ in rows if node not in (*stale_ids, 'foreign')}
    files['core/retired.py'] = 'retired'
    for path, value in files.items():
        (workspace / path).parent.mkdir(exist_ok=True, parents=True)
        (workspace / path).write_text(value)
    for id_, path, value, text, symbol in rows:
        # Project names differ only in case. Separate tasks have distinct L0 evidence.
        owner = other if id_ == 'foreign' else service
        task = 'prior-' + id_
        owner.store.begin_task(task, owner.project_id, 'inspect source', DATE)
        digest = hashlib.sha256(value.encode()).hexdigest()
        meta = dict(path=path, after_hash=digest, verified=False)
        base = dict(project_id=owner.project_id, task_id=task, created_at=DATE)
        source = model.MemoryNode('raw-'+id_, layer='L0', node_type='tool_result', content=text, **base)
        node = model.MemoryNode(id_, layer='L1', node_type='code_change', content=text, metadata=meta, **base)
        owner.store.put_node(source)
        owner.store.put_node(node)
        owner.store.put_edge(model.MemoryEdge(id_, source.node_id, 'DERIVED_FROM', task, DATE))
        for kind, name in [('File', path), ('Function', symbol)]:
            if name:
                entity_id = owner.store.entity_id(owner.project_id, kind, name)
                owner.store.put_entity(model.Entity(entity_id, owner.project_id, kind, name, name))
                owner.store.link_entity(id_, entity_id, 'mentions')
        owner.store.finish_task(task, 'completed', DATE)
    return files


class ReplayClient:
    """Use the first visible location hint, then read its file. No access to relevance labels."""
    def complete(self, messages, tools):
        if messages[-1]['role'] == 'tool':
            payload = json.loads(messages[-1]['content'])
            return ModelMessage(content=str(payload.get('result', {}).get('content', 'missing')))
        for message in messages:
            content = message.get('content', '')
            hint = re.search(r'location=([\w/]+\.py)', content)
            if hint and '[RETRIEVED PROJECT MEMORY]' in content:
                return ModelMessage(tool_calls=(ModelToolCall('inspect', ModelFunction('read_file', json.dumps({'path': hint[1]}))),))
        return ModelMessage(content='unknown')


class FrozenRecall:
    """Read-only candidate view; keep the same tools, budget, and checker in every arm."""
    def __init__(self, hits):
        self.hits = hits

    def retrieve(self, task):
        return self.hits

    def begin_task(self, *args): pass
    def record_tool_call(self, *args): return ''
    def record_tool_result(self, *args): pass
    def finish_task(self, *args): pass


def select(arm, service, query):
    if arm == 'B0':
        return []
    if arm == 'B2':
        return service.retriever.ranking_only(query, K)
    return service.retrieve(query, K)


def action(name, **kwargs):
    return ModelMessage(tool_calls=(ModelToolCall(name, ModelFunction(name, json.dumps(kwargs))),))


class FollowRegistry:
    """Same scripted consumer in every arm: follow a recalled location or inspect the registry."""
    def complete(self, messages, tools):
        last = messages[-1]
        if last['role'] != 'tool':
            text = ' '.join(m['content'] for m in messages if '[RETRIEVED' in (m.get('content') or ''))
            hint = re.search(r'location=(\w+\.txt)', text)
            return action('read_file', path=hint[1] if hint else 'registry.py')
        result = json.loads(last['content'])['result']
        if result['path'] == 'registry.py':
            return action('read_file', path=re.search(r'location=(\w+\.txt)', result['content'])[1])
        if result['path'] == 'answer.txt':
            return ModelMessage(content='Ready for independent check.')
        return action('write_file', path='answer.txt', content=result['content'])


def longitudinal(root, service_type, arm, changed):
    start = time.perf_counter()
    root.mkdir()
    for path, text in [('old.txt','one'), ('new.txt','two'), ('registry.py','# initial')]:
        (root/path).write_text(text)
    def new_session(client, mem):
        return AgentSession(client, ToolRouter(ToolRuntime(root)), memory=mem, trace=lambda _: None)
    def check(path, expected):
        code = ('import json,pathlib; print(json.dumps({"checks":{"value":pathlib.Path(' + repr(path)
                + ').read_text()==' + repr(expected) + '}}))')
        return TaskContract('code', (path,), check_argv=(sys.executable, '-c', code), required_checks=('value',), max_attempts=1)
    registry = '# location=old.txt'
    def reopen():
        return service_type(root, trace=lambda _: None)
    producer = new_session(MockModelClient([action('write_file', path='registry.py', content=registry), ModelMessage(content='done')]), reopen())
    initial = producer.send('install registry.py', contract=check('registry.py', registry)).report
    if initial.acceptance['status'] != 'accepted':
        raise RuntimeError('invalid producer fixture')
    if changed:
        (root/'registry.py').write_text('# location=new.txt')
    expected = 'two' if changed else 'one'
    query = 'registry.py'
    hits = select(arm, reopen(), query)
    consumer = new_session(FollowRegistry(), FrozenRecall(hits))
    result = consumer.send(query, contract=check('answer.txt', expected)).report
    return dict(status=result.status, elapsed_ms=round(1000*(time.perf_counter()-start), 2), producer=initial.acceptance['status'], accepted=result.acceptance['status'],
                scored=(root/'answer.txt').read_text()==expected, tools=len(result.tool_executions),
                requests=len(result.context_steps), injected=[h.node.node_type for h in hits])


def run_arm(directory, arm, *, records=ROWS, queries=QUERIES, stale_ids=('old',), run_paired=True):
    prefix = 'baseline_agent' if arm == 'B1' else 'trace_agent'
    Service = importlib.import_module(prefix + '.memory.service').MemoryService
    model = importlib.import_module(prefix + '.memory.models')
    workspace, other_root = directory / 'Project', directory / 'project'
    workspace.mkdir(parents=True)
    other_root.mkdir(exist_ok=True)
    if workspace.samefile(other_root):
        raise RuntimeError('case-sensitive fixture filesystem required')
    db = directory / 'history.db'
    def open_service(path):
        return Service(path, database=db, trace=lambda _: None)
    files = seed(open_service(workspace), model, workspace, open_service(other_root), records, stale_ids)
    size = db.stat().st_size
    rows = []
    for query, labels, expected in queries:
        memory = open_service(workspace)
        start = time.perf_counter_ns()
        hits = select(arm, memory, query)
        elapsed = (time.perf_counter_ns()-start)/1e6
        session = AgentSession(ReplayClient(), ToolRouter(ToolRuntime(workspace)), memory=FrozenRecall(hits), trace=lambda _: None)
        report = session.send(query, contract=TaskContract('read_only')).report
        ids = [h.node.node_id for h in hits]
        ranks = [i for i, id_ in enumerate(ids, 1) if id_ in labels]
        # Duplicates denote one relevant fact and cannot contribute two hits.
        sent = [v['node_id'] for step in report.context_steps for v in step['memory_views'] if v['visible_estimate']]
        rows.append(dict(status=report.status, elapsed_ms=round((time.perf_counter_ns()-start)/1e6, 2), query=query, ids=ids, recall=int(bool(ranks)), precision=int(bool(ranks))/K,
                         rr=1/ranks[0] if ranks else 0, positive=bool(labels), sent=sent,
                         accepted=report.acceptance['status'], scored=report.answer == files.get(expected, 'unknown'),
                         requests=len(report.context_steps), tools=len(report.tool_executions), ms=round(elapsed, 3)))
    positive = [r for r in rows if r['positive']]
    sent = [i for r in rows for i in r['sent']]
    paired = {name: longitudinal(directory / name, Service, arm, changed) for name, changed in [('stable', False), ('changed', True)]} if run_paired else {}
    return dict(rows=rows, paired=paired, **{key: statistics.mean(r[key] for r in positive) for key in ('recall','precision','rr')},
                stale=sum(i in stale_ids for i in sent), foreign=sent.count('foreign'), injected=len(sent),
                score=sum(r['scored'] for r in rows), median_ms=statistics.median(r['ms'] for r in rows), seed_bytes=size)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-only', action='store_true')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        baseline(root)
        print(json.dumps({arm: run_arm(root / arm, arm) for arm in (['B1'] if args.baseline_only else ['B0','B1','B2','B3'])}, indent=2))


if __name__ == '__main__':
    main()
