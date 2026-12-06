"""Local, versioned turn journal. One SQLite file per task, outside the workspace."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import json
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path

from .acceptance import ContractRun, TaskContract, fingerprint
from .context import _groups
from .llm import ModelUsage
from .memory.recorder import TaskTrace, TraceRecorder
from .memory.store import SQLiteMemoryStore
from .memory.models import RetrievedMemory, TraceStep
from .observations import capacity_setting, compact
from .runtime import RuntimeState, utc_timestamp


class CheckpointError(RuntimeError):
    pass


class Paused(CheckpointError):
    """Run is durable and the owner released the writer lock."""


FORMAT = 1
SECRET = re.compile(r'(?:\bsk-[\w-]{16,}|\bgh[pousr]_[\w]{20,}|-----BEGIN [^\n]*PRIVATE KEY|'
                    r'\bBearer\s+[\w.=/+-]{8,}|(?:api[_-]?key|access[_-]?token|password|secret[_-]?key)'
                    r'[\\"\s\']*[:=][\\"\s\']*[^\s,}\"\'\\]{6,})', re.I)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def safe_text(text, provider_key=None):
    keys = (os.environ.get('OPENAI_API_KEY'), provider_key)
    if any(isinstance(key,str) and key and key in text for key in keys) or SECRET.search(text):
        raise CheckpointError('sensitive content cannot be checkpointed')


def provider_identity(client):
    transport = getattr(client, 'client', None)
    url = getattr(transport, 'base_url', None)
    return dict(model=getattr(client,'model',None), adapter=type(client).__qualname__,
                route_digest=digest(str(url)) if url else None)


def json_value(value):
    if isinstance(value, set):
        return sorted(value)
    raise TypeError(type(value).__name__)


class Journal:
    def __init__(self, workspace, task_id):
        if not isinstance(task_id,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}', task_id):
            raise CheckpointError('invalid checkpoint ID')
        if workspace is None:
            raise CheckpointError('checkpoint requires a filesystem workspace')
        self.workspace = Path(workspace).resolve()
        self.project = digest(os.fsdecode(self.workspace))
        state = Path(os.getenv('XDG_STATE_HOME') or Path.home()/'.local'/'state')
        root = Path(os.getenv('TRACE_CHECKPOINT_DIR') or state/'traceagent'/'checkpoints').resolve()
        if root.is_relative_to(self.workspace):
            raise CheckpointError('checkpoint directory must be outside the workspace')
        self.directory = root / self.project
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        safe_text(task_id)
        self.check_text = safe_text
        self.task_id = task_id
        self.path = self.directory / (task_id + '.db')
        self.revision = 0
        self.tool_limit = capacity_setting('TRACE_CHECKPOINT_MAX_TOOL_CALLS', 256)
        self.max_bytes = capacity_setting('TRACE_CHECKPOINT_MAX_BYTES', 16 * 1024**2)

    @contextmanager
    def writer(self):
        # A separate, held SQLite transaction survives individual journal commits and is
        # released by the OS on process death. Never unlink the lock while another opener exists.
        with closing(sqlite3.connect(self.path.with_suffix('.lock'), timeout=0)) as guard:
            try:
                guard.execute('BEGIN EXCLUSIVE')
            except sqlite3.OperationalError as exc:
                raise CheckpointError('checkpoint already has a writer') from exc
            yield

    def signature(self, text, create=False):
        # A local application key outside both workspace and task files. The SQLite
        # transaction serializes first use by concurrent processes.
        key_path = self.directory / '.integrity.sqlite'
        if not create and not key_path.exists():
            raise CheckpointError('checkpoint integrity key unavailable')
        with closing(sqlite3.connect(key_path)) as db, db:
            if create:
                db.execute('CREATE TABLE IF NOT EXISTS signing(id INTEGER PRIMARY KEY, key BLOB NOT NULL)')
                db.execute('INSERT OR IGNORE INTO signing VALUES(1,?)', (secrets.token_bytes(32),))
            row = db.execute('SELECT key FROM signing WHERE id=1').fetchone()
            if not row:
                raise CheckpointError('checkpoint integrity key unavailable')
        return hmac.digest(row[0], text.encode(), 'sha256').hex()

    def save(self, phase, step, state, *, transaction=None):
        data = dict(version=FORMAT, task_id=self.task_id, project=self.project, workspace=str(self.workspace),
                    revision=self.revision+1, phase=phase, step=step, updated=utc_timestamp(), state=state)
        text = json.dumps(data, ensure_ascii=False, separators=(',', ':'), default=json_value, allow_nan=False)
        self.check_text(text)
        if phase not in {'terminal', 'blocked'} and len(text.encode()) > self.max_bytes:
            raise CheckpointError('checkpoint payload exceeds capacity')
        if transaction is not None:
            transaction.execute('ATTACH DATABASE ? AS journal', (str(self.path),))
            if self.revision == 0:
                self._create_head(transaction, 'journal.head')
            self._replace(transaction, 'journal.head', text)
        else:
            with closing(sqlite3.connect(self.path)) as db, db:
                self._create_head(db, 'head')
                self._replace(db, 'head', text)
        self.revision += 1

    @staticmethod
    def _create_head(db, table):
        db.execute(f'CREATE TABLE IF NOT EXISTS {table}(id INTEGER PRIMARY KEY CHECK(id=1),revision INTEGER,body TEXT,sha TEXT)')

    def _replace(self, db, table, text):
        if self.revision == 0:
            db.execute(f'INSERT INTO {table} VALUES(1,?,?,?)', (1, text, self.signature(text, create=True)))
        else:
            count = db.execute(f'UPDATE {table} SET revision=?,body=?,sha=? WHERE id=1 AND revision=?',
                               (self.revision+1, text, self.signature(text), self.revision)).rowcount
            if count != 1:
                raise CheckpointError('checkpoint revision mismatch')

    def block(self, step, reason, max_steps, *, transaction=None, initial=None):
        # Preserve the previous safe cursor and references for review. Do not persist
        # the rejected content or treat the earlier cursor as executable.
        state = self.load()['state'] if self.revision else (initial or {})
        state['reason'] = reason
        state['budget'] = {**state.get('budget', {}), 'max_steps': max_steps, 'remaining': max_steps-step}
        self.save('blocked', step, state, transaction=transaction)

    def load(self):
        if not self.path.is_file():
            raise CheckpointError('checkpoint not found for this project')
        try:
            with closing(sqlite3.connect(self.path.as_uri()+'?mode=ro', uri=True)) as db:
                rev, text, checksum = db.execute('SELECT revision,body,sha FROM head WHERE id=1').fetchone()
            if not hmac.compare_digest(self.signature(text), checksum):
                raise CheckpointError('checkpoint checksum mismatch')
            data = json.loads(text)
            if data['version'] != FORMAT:
                raise CheckpointError('unsupported checkpoint version')
            if (data['revision'],data['task_id'],data['workspace'],data['project']) != (rev,self.task_id,str(self.workspace),self.project):
                raise CheckpointError('checkpoint identity or revision mismatch')
        except (ValueError, TypeError, KeyError, sqlite3.Error) as exc:
            raise CheckpointError('corrupt checkpoint') from exc
        self.revision = rev
        return data

    def inspect(self):
        data = self.load()
        state = data['state']
        try:
            with self.writer():
                live = False
        except CheckpointError:
            live = True
        phase = data['phase']
        status = ('running' if live else 'waiting_review' if phase in {'tool_started','checking','blocked'}
                  else 'interrupted' if phase not in {'paused','terminal'} else phase)
        runtime_status = state.get('status', status)
        lifecycle = status
        if phase == 'terminal':
            if runtime_status == 'completed':
                lifecycle = 'succeeded' if state.get('acceptance') == 'accepted' else 'unverified'
            elif runtime_status in {'step_limit', 'tool_limit', 'model_output_limit', 'context_budget_exceeded'}:
                lifecycle = 'budget_exhausted'
            else:
                lifecycle = 'cancelled' if runtime_status == 'cancelled' else 'failed'
        previous = (state.get('runtime') or {}).get('snapshot')
        changed = None
        if previous is not None and not live:
            current, error = RuntimeState.workspace_snapshot(self.workspace)
            if not error:
                changed = sorted(p for p in current.keys() | previous.keys() if current.get(p) != previous.get(p))
        inflight = state.get('inflight') or {}
        guidance = {'tool_started':'Tool result is unknown. Inspect changed paths and the original call before closing.',
                    'checking':'Acceptance result is unknown. Inspect checker effects before closing.',
                    'model_started':'Inference slot reserved. Resume continues with the remaining budget.'}
        return dict(id=self.task_id, phase=phase, status=runtime_status, lifecycle=lifecycle, step=data['step'],
                    revision=self.revision, bytes=self.path.stat().st_size, updated=data['updated'],
                    reason=state.get('reason') or guidance.get(phase), budget=state.get('budget'), call=inflight or None,
                    acceptance=state.get('acceptance'), verification=state.get('verification'),
                    changed_since_checkpoint=changed, memory_task=state.get('memory_task') or (state.get('memory') or {}).get('task'),
                    cleanup_eligible=phase=='terminal' and not live)

    def cancel(self):
        """Explicitly retire an inactive turn after review, without replaying its pending action."""
        with self.writer():
            data = self.load()
            state = data['state']
            if data['phase'] == 'terminal':
                raise CheckpointError('checkpoint is already terminal')
            summary = dict(status='cancelled', reason='closed by caller at ' + data['phase'],
                           budget=state.get('budget'), inflight=state.get('inflight'), session=state.get('session'),
                           verification='unverified', acceptance='pending')
            ref = state.get('memory')
            if ref:
                if not Path(ref['path']).is_file():
                    raise CheckpointError('memory database missing; evidence retained')
                store = SQLiteMemoryStore(ref['path'])
                with store.transaction(write=True) as db:
                    nodes = store.task_nodes(ref['task'], 'L0')
                    if not nodes or any(n.project_id != ref['project'] for n in nodes) or nodes[-1].node_type == 'final_answer':
                        raise CheckpointError('memory trace inconsistent; review required')
                    trace = TaskTrace(ref['task'],ref['project'],nodes[0].content,[n.node_id for n in nodes],len(nodes))
                    TraceRecorder(store,ref['project']).final(trace,summary['reason'],'cancelled')
                    store.finish_task(trace.task_id,'cancelled',utc_timestamp())
                    summary['memory_task'] = trace.task_id
                    self.save('terminal',data['step'],summary,transaction=db)
            else:
                self.save('terminal',data['step'],summary)
        return self.inspect()

    def prune(self, apply=False):
        with self.writer():
            data = self.load()
            if data['phase'] != 'terminal':
                raise CheckpointError('only a terminal checkpoint can be pruned')
            size = self.path.stat().st_size
            if apply:
                self.path.unlink()
            return dict(task_id=self.task_id, bytes=size, removed=apply)


def valid_calls(message):
    ids = [c.get('id') for c in message['tool_calls']]
    return all(isinstance(i,str) and i for i in ids) and len(ids) == len(set(ids))


def pack_history(messages, observations, records):
    packed = []
    sources = {r['result']: r['source'] for r in records if r.get('source')}
    for index, message in enumerate(messages):
        text = compact(message)
        safe_text(text)
        # Use a typed envelope so user-controlled JSON cannot create a reference.
        if index in sources:
            packed.append(['l0', [sources[index], message['tool_call_id'], digest(text)]])
            continue
        packed.append(['ref', observations.save(text)] if len(text.encode()) > 1024 else ['inline', message])
    return packed


def unpack_history(packed, observations, memory):
    result = []
    for kind, data in packed:
        if kind == 'ref':
            data = json.loads(observations.original(data))
        elif kind == 'l0':
            ref, call_id, checksum = data
            node = memory.store.get_node(ref)
            m = node.metadata
            prefix = f"Step {m['step']}: {m['tool_name']} returned "
            if (node.project_id != memory.project_id or node.node_type != 'tool_result' or m['call_id'] != call_id
                    or not node.content.startswith(prefix)):
                raise CheckpointError('invalid L0 tool result')
            data = dict(role='tool', tool_call_id=call_id, content=node.content[len(prefix):])
            if digest(compact(data)) != checksum:
                raise CheckpointError('tool result checksum mismatch')
        elif kind != 'inline':
            raise CheckpointError('invalid message envelope')
        result.append(data)
    return result


def memory_refs(memory, recalled):
    if memory is None:
        return None
    if not hasattr(memory, 'store') or memory.current is None:
        raise CheckpointError('durable memory task unavailable')
    items = []
    for item in recalled:
        items.append(dict(id=item.node.node_id, hash=fingerprint(asdict(item.node)), score=item.score,
                          matched=item.matched_entities, entities=item.entities, kind=item.evidence_kind,
                          validity=item.validity, trace=[(s.node_id, digest(s.content), s.relation_from_parent) for s in item.trace]))
    return dict(path=str(memory.store.path.resolve()), mode=memory.mode, project=memory.project_id,
                task=memory.current.task_id, events=list(memory.current.event_ids), items=items,
                event_hash=fingerprint([asdict(n) for n in memory.store.task_nodes(memory.current.task_id, 'L0')]))


def restore_memory(memory, ref, task):
    if not ref and memory is None:
        return []
    if not ref or not hasattr(memory, 'store') or (str(memory.store.path.resolve()), memory.mode, memory.project_id) != (
            ref['path'], ref['mode'], ref['project']):
        raise CheckpointError('memory project, mode or database changed')
    nodes = memory.store.task_nodes(ref['task'], 'L0')
    if (not nodes or nodes[0].content != task or [n.node_id for n in nodes] != ref['events']
            or any(n.project_id != memory.project_id for n in nodes)
            or ref['event_hash'] != fingerprint([asdict(n) for n in nodes])):
        raise CheckpointError('memory trace absent or advanced beyond checkpoint')
    for node in nodes:
        observation = node.metadata.get('result', {}).get('result', {}) if node.node_type == 'tool_result' else {}
        if isinstance(observation, dict) and observation.get('observation_ref'):
            page = memory.read_source(node.node_id, length=1)
            if observation['observation_ref'] != page.get('sha256') or not memory.store.original_intact(node.node_id):
                raise CheckpointError('durable tool observation missing or corrupt')
    recalled = []
    for item in ref['items']:
        node = memory.store.get_node(item['id'])
        if node.project_id != memory.project_id or fingerprint(asdict(node)) != item['hash']:
            raise CheckpointError('recalled node changed')
        trace = []
        for node_id, checksum, relation in item['trace']:
            source = memory.store.get_node(node_id)
            if source.project_id != memory.project_id or source.task_id != node.task_id or digest(source.content) != checksum:
                raise CheckpointError('recalled source changed')
            trace.append(TraceStep(node_id,source.layer,source.node_type,source.content,relation))
        recalled.append(RetrievedMemory(node,item['score'],trace,item['matched'],item['entities'],item['validity'],item['kind']))
    memory.current = TaskTrace(ref['task'], memory.project_id, task, list(ref['events']), len(nodes))
    return recalled


def tool_policy(router):
    return dict(names=list(router.tool_names), timeout=router.runtime.command_timeout, output=router.runtime.max_output_chars)


def snapshot(session, phase, step, inflight=None):
    turn = session._active_turn
    run = session._contract_run
    history = pack_history(session.messages, session.observations, turn['records'])
    return dict(session=session.session_id, turn=session.turn_count, task=turn['task'], started=turn['started'],
                index=turn['index'], messages=history, contract=asdict(run) if run else None,
                contract_hash=fingerprint(asdict(run.contract)) if run else None,
                runtime=asdict(session.runtime), changes=sorted(session._turn_changes),
                usage=[asdict(v) if v else None for v in session._turn_model_usage], context=session._context_steps,
                retrieval=session._retrieval_trace, memory=memory_refs(session.memory, turn['recalled']),
                observation_refs=session.observations.references(), provider=provider_identity(session.client),
                budget=dict(max_steps=session.max_steps, remaining=session.max_steps-step,
                            attempts_used=len(run.attempts)+(phase=='checking') if run else 0,
                            max_attempts=run.contract.max_attempts if run else 0,
                            tool_limit=session._journal.tool_limit, tools_started=len(turn['records'])+(phase=='tool_started'), retries=0),
                tool_policy=tool_policy(session.router),
                context_budget=asdict(session.context_budget), records=turn['records'], inflight=inflight)


def restore(session, data):
    state = data['state']
    budget = state['budget']
    step = data['step']
    if not 0 <= step <= budget['max_steps'] or budget['remaining'] != budget['max_steps']-step:
        raise CheckpointError('inconsistent step budget')
    if len(state['usage']) + (data['phase']=='model_started') != step or budget['retries'] != 0:
        raise CheckpointError('inconsistent inference ledger')
    if state['context_budget'] != asdict(session.context_budget) or state['provider'] != provider_identity(session.client):
        raise CheckpointError('model or context budget changed')
    if state['tool_policy'] != tool_policy(session.router):
        raise CheckpointError('tool limits or tool registry changed')
    session._journal.tool_limit = budget['tool_limit']
    run = state['contract']
    if run:
        contract = TaskContract(**run['contract'])
        if fingerprint(asdict(contract)) != state['contract_hash'] or len(run['attempts']) != budget['attempts_used']:
            raise CheckpointError('invalid contract or attempt budget')
        run = ContractRun(**{**run,'contract':contract})
    session.observations.restore_references(state['observation_refs'])
    recalled = restore_memory(session.memory,state['memory'],state['task'])
    messages = unpack_history(state['messages'], session.observations, session.memory)
    index = state['index']
    if messages[index] != {'role':'user','content':state['task']}:
        raise CheckpointError('invalid goal cursor')
    # Only a documented suffix of the current multi-call group may be unresolved.
    remaining = []
    if data['phase']=='tools_ready':
        call_index = state['inflight']['assistant']
        calls = messages[call_index]['tool_calls']
        results = messages[call_index+1:]
        if [r.get('tool_call_id') for r in results] != [c['id'] for c in calls[:len(results)]]:
            raise CheckpointError('invalid pending tool cursor')
        remaining = calls[len(results):]
    _groups(messages+[dict(role='tool',tool_call_id=c['id']) for c in remaining],index)
    executions = []
    for entry in state['records']:
        msg = messages[entry['result']]
        call = messages[entry['assistant']]['tool_calls'][entry['ordinal']]
        if msg.get('tool_call_id') != call['id']:
            raise CheckpointError('tool evidence ID mismatch')
        executions.append(session._tool_execution(entry['step'],call['id'],call['function']['name'],
            call['function']['arguments'],msg['content'],entry['started_at'],entry['finished_at'],entry['duration_ms']))
    if len(executions) != budget['tools_started']:
        raise CheckpointError('inconsistent tool ledger')
    fields = state['runtime']
    for field in ('pending_files','changed_files','verified_files'):
        fields[field] = set(fields[field])
    session.runtime = RuntimeState(**fields)
    session._contract_run = run
    session._context_steps = state['context']
    session._retrieval_trace = state['retrieval']
    session._turn_model_usage = [ModelUsage(**v) if v else None for v in state['usage']]
    session._turn_changes = set(state['changes'])
    session.messages = messages
    session.session_id = state['session']
    session.turn_count = state['turn']
    session.max_steps = budget['max_steps']
    session._active_turn = dict(task=state['task'], started=state['started'], index=index,
                                recalled=recalled, executions=executions, records=state['records'])
