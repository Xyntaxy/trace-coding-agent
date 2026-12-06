"""Build a bounded request view without rewriting the session's execution history."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from hashlib import sha256
import json

from .observations import compact, excerpt


@dataclass(frozen=True)
class ContextBudget:
    window: int = 32768
    output: int = 2048
    margin: int = 256

    def __post_init__(self):
        if (any(type(v) is not int for v in (self.window, self.output, self.margin)) or
                self.output <= 0 or self.margin < 0 or self.input_limit <= 0):
            raise ValueError('context window must exceed output reserve plus nonnegative safety margin')

    @property
    def input_limit(self):
        return self.window - self.output - self.margin


def estimate(value) -> int:
    # Unknown tokenizer: budget one unit per UTF-8 byte plus framing per item.
    return len(compact(value).encode()) + 4


class ContextError(Exception):
    def __init__(self, status, manifest):
        self.status = status
        self.manifest = manifest
        super().__init__(f'{status}: {manifest["reason"]}')


@dataclass(frozen=True)
class RecallCandidate:
    text: str
    node_id: str
    source_ids: tuple[str, ...]

    @classmethod
    def from_evidence(cls, text, evidence):
        sources = tuple(step['node_id'] for step in evidence.get('trace', []) if step['layer'] == 'L0')
        return cls(text, evidence['node_id'], sources[:3])


@dataclass
class Group:
    index: int
    messages: list[dict]
    source: str
    pinned: bool = False
    tools: list[dict] = field(default_factory=list)


def _groups(history, user_index):
    groups = []
    i = 1
    while i < len(history):
        message = history[i]
        role = message['role']
        if role == 'tool':
            raise ValueError('orphan tool result')
        calls = message.get('tool_calls', [])
        items = history[i:i+1+len(calls)]
        if calls:
            ids = [c.get('id') for c in calls]
            results = [r.get('tool_call_id') for r in items[1:] if r['role'] == 'tool']
            if (role != 'assistant' or not all(isinstance(x, str) and x for x in ids) or
                    len(set(ids)) != len(ids) or len(results) != len(ids) or set(results) != set(ids)):
                raise ValueError('incomplete or ambiguous tool call group')
        if role != 'system' or i > user_index:
            source = 'task' if i == user_index else 'feedback' if role == 'system' else 'history'
            groups.append(Group(i, items, source, i == user_index))
        i += len(items)
    return groups


def _payload(text):
    try:
        payload = json.loads(text)
    except ValueError:
        payload = None
    if not isinstance(payload, dict) or not isinstance(payload.get('result', {}), dict):
        return {'ok': False, 'error': 'Malformed tool observation', 'result': {'content': text}}
    return payload


def _preview(message, store, duplicate):
    text = message['content']
    payload = _payload(text)
    result = payload.get('result', {})
    ref = result.get('observation_ref') or store.save(text)
    summary = {k: result[k] for k in ('path', 'command', 'exit_code', 'timed_out', 'changed', 'after_hash',
                                      'ref', 'offset', 'next_offset') if k in result}
    if not duplicate:
        for key in ('stdout', 'stderr', 'diff', 'content'):
            if result.get(key):
                summary[key] = excerpt(result[key], 600)
        for key in ('files', 'matches'):
            if result.get(key):
                summary[key] = result[key][:2] + (result[key][-1:] if len(result[key]) > 2 else [])
    view = {**payload, 'result': summary, 'historical_observation': ref,
            'view': 'repeated' if duplicate else 'excerpt'}
    return {**message, 'content': compact(view)}, ref


def _charges(group):
    amount = Counter()
    for message in group.messages:
        source = group.source
        if message['role'] == 'tool':
            source = 'tool_output'
        elif message.get('tool_calls'):
            source = 'tool_calls'
        amount[source] += estimate(message)
    return amount

def _shrink(group, excess, store):
    for j, info in enumerate(group.tools, 1):
        if excess <= 0:
            break
        message = group.messages[j]
        if info['reason'] != 'full' or info['bytes'] <= 256:
            continue
        # Never truncate the explicit page that the caller just requested.
        if 'next_offset' in _payload(message['content']).get('result', {}):
            continue
        short, ref = _preview(message, store, False)
        saving = estimate(message) - estimate(short)
        if saving > 0:
            group.messages[j] = short
            excess -= saving
            info.update(reason='budget_excerpt', observation_ref=ref, visible_bytes=len(short['content'].encode()))
    return excess


def build_context(history, user_index, contract, state, memories, schemas, budget, store, *, excluded=None):
    """Return wire messages and metadata. The caller associates usage only after complete()."""
    manifest = dict(budget=asdict(budget), input_limit=budget.input_limit, estimator='utf8-json-bytes-v1',
                    retrieved=len(memories), injected=[], memory_views=[], omitted_memories=[], omitted_groups=[], tool_views=[], retained=[],
                    actual_prompt_tokens=None, actual_minus_estimate=None, sent=False)
    try:
        groups = _groups(history, user_index)
    except ValueError as exc:
        manifest['reason'] = str(exc)
        raise ContextError('context_protocol_error', manifest) from exc

    prefix = [Group(-4, [history[0]], 'system', True)]
    if contract:
        prefix.append(Group(-2, [dict(role='system', content=contract)], 'contract', True))
    if state:
        prefix.append(Group(-1, [dict(role='system', content='Runtime state: '+compact(state))], 'state', True))
    seen = set()
    latest_failure = None
    for group in reversed(groups):
        for j, message in enumerate(group.messages[1:], 1):
            text = message['content']
            data = text.encode()
            digest = sha256(data).hexdigest()
            payload = _payload(text)
            result = payload.get('result', {})
            failure = not payload.get('ok') or result.get('timed_out') or result.get('exit_code') not in (None, 0)
            if failure and latest_failure is None and (group.index > user_index or state.get('pending')):
                latest_failure = group
            repeated = digest in seen
            seen.add(digest)
            info = dict(index=group.index+j, bytes=len(data), original_bytes=result.get('original_bytes', len(data)),
                        sha256=digest, visible_bytes=len(data), reason='full')
            group.tools.append(info)
            if repeated and len(data) > 256:
                short, ref = _preview(message, store, True)
                if len(short['content'].encode()) < len(data):
                    group.messages[j] = short
                    info.update(visible_bytes=len(short['content'].encode()), reason='repeated', observation_ref=ref)
    if latest_failure:
        latest_failure.pinned = True
    if groups:
        groups[-1].pinned = True
    for group in reversed(groups):
        if group.source == 'feedback':
            group.pinned = True
            break

    costs = Counter(framing=8, schemas=estimate(schemas))
    selected = []

    required = prefix + [g for g in groups if g.pinned]
    excess = costs.total() + sum(_charges(g).total() for g in required) - budget.input_limit
    for group in required:
        excess = _shrink(group, excess, store)
        costs.update(_charges(group))
        selected.append(group)
        manifest['retained'].append(dict(source=group.source, index=group.index))
    if costs.total() > budget.input_limit:
        manifest.update(reason='required instructions, task, state or latest interaction exceed input budget',
                        by_source=dict(costs), estimated_input=costs.total())
        raise ContextError('context_budget_exceeded', manifest)

    optional = [g for g in reversed(groups) if not g.pinned]
    # Reserve a fixed-width reference only under pressure. It indexes original groups, including
    # the actions and arguments that cannot be represented faithfully in a short summary.
    def archive_message(ref):
        return dict(role='system', content='Earlier interactions: read_observation(ref) for the chronological index. ref='+ref)

    archive_cost = estimate(archive_message('0'*64))
    available = budget.input_limit - costs.total()
    optional_cost = sum(_charges(g).total() for g in optional)
    reserve = archive_cost if optional and (optional_cost > available or memories) else 0
    def admit_history(group):
        remaining = budget.input_limit - costs.total() - reserve
        _shrink(group, _charges(group).total() - remaining, store)
        amount = _charges(group)
        if amount.total() <= remaining:
            selected.append(group)
            costs.update(amount)
        else:
            manifest['omitted_groups'].append(group.index)
            for info in group.tools:
                info.update(reason='group_omitted', visible_bytes=0)
    for group in optional:
        if group.index > user_index:
            admit_history(group)
    # Current ranked recall has priority over conversation from older turns.
    memory_messages = []
    for i, candidate in enumerate(memories):
        if excluded and i in excluded:
            manifest['omitted_memories'].append(dict(rank=i, reason=excluded[i]))
            manifest['memory_views'].append(dict(rank=i, node_id=candidate.node_id, source_ids=list(candidate.source_ids),
                                                 view=excluded[i], visible_estimate=0))
            continue
        header = '[RETRIEVED PROJECT MEMORY] Historical observation; prefer current evidence.\n'
        msg = dict(role='user', content=header + candidate.text)
        remaining = budget.input_limit - costs.total() - reserve
        cost = estimate(msg)
        decision = dict(rank=i, node_id=candidate.node_id, source_ids=list(candidate.source_ids),
                        full_estimate=cost, visible_estimate=0)
        form = 'full'
        if cost > remaining and candidate.source_ids:
            # Retain provenance and page the original rendered memory if it cannot fit intact.
            # Only store a page when its reference actually fits in the request.
            preview = dict(node_id=candidate.node_id, sources=candidate.source_ids,
                           observation_ref='0' * 64, excerpt=excerpt(candidate.text, 360))
            msg = dict(role='user', content=header + compact(preview))
            cost = estimate(msg)
            if cost <= remaining:
                ref = store.save(compact({'memory': candidate.text}))
                preview['observation_ref'] = ref
                msg['content'] = header + compact(preview)
                decision['observation_ref'] = ref
                form = 'excerpt'
        if cost <= remaining:
            costs['memory'] += cost
            memory_messages.append(msg)
            manifest['injected'].append(i)
            decision.update(view=form, visible_estimate=cost)
        else:
            manifest['omitted_memories'].append(dict(rank=i, reason='input_budget'))
            decision['view'] = 'omitted_budget'
        manifest['memory_views'].append(decision)
    for group in optional:
        if group.index < user_index:
            admit_history(group)
    if manifest['omitted_groups']:
        if costs.total() + archive_cost > budget.input_limit:
            costs['history'] += archive_cost
            manifest.update(reason='required history reference exceeds input budget', by_source=dict(costs),
                            estimated_input=costs.total())
            raise ContextError('context_budget_exceeded', manifest)
        entries = []
        omitted = set(manifest['omitted_groups'])
        for group in groups:
            if group.index in omitted:
                original = history[group.index:group.index+len(group.messages)]
                entries.append(dict(index=group.index, role=original[0]['role'],
                                    actions=[c['function']['name'] for c in original[0].get('tool_calls', [])],
                                    ref=store.save(compact(original))))
        manifest['history_ref'] = store.save(compact(entries))
        selected.append(Group(-3, [archive_message(manifest['history_ref'])], 'history'))
        costs['history'] += archive_cost

    selected.sort(key=lambda g: g.index)
    messages = [m for group in selected for m in group.messages]
    messages[1:1] = memory_messages
    manifest.update(by_source=dict(costs), estimated_input=costs.total(),
                    tool_views=[info for group in groups for info in group.tools])
    return messages, manifest
