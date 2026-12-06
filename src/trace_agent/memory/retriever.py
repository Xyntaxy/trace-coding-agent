from __future__ import annotations

import re

from ..acceptance import fingerprint
from .models import RetrievedMemory, TraceStep
from .store import SQLiteMemoryStore

TOKEN_PATTERN = re.compile(r"[\w./\\:-]+")


class MemoryRetriever:
    def __init__(self, store: SQLiteMemoryStore, project_id: str) -> None:
        self.store = store
        self.project_id = project_id

    def ranking_only(self, text, limit=5):
        """Offline ablation: same candidate pool and ranking, without eligibility or merging."""
        return self.query_with_trace(text, limit, apply_policy=False)[0]

    def query(self, text, limit=5, *, snapshot=None, contract=None):
        return self.query_with_trace(text, limit, snapshot=snapshot, contract=contract)[0]

    def query_with_trace(self, text, limit=5, *, snapshot=None, contract=None, apply_policy=True):
        terms = list(dict.fromkeys(t.replace('\\', '/').removeprefix('./').strip('/:-').rstrip('.') for t in TOKEN_PATTERN.findall(text)))
        terms = [t for t in terms if t][:20]
        manifest = dict(status='empty_query', candidates=[])
        if not terms or limit <= 0:
            return [], manifest
        cap = max(20, 5 * limit)
        lookup = list(dict.fromkeys([*terms, *(t.casefold() for t in terms)]))
        query = ' OR '.join(f'"{t}"' for t in terms)
        lexical = self.store.search(self.project_id, query, cap)
        ranks = {n.node_id: raw for n, raw in lexical}
        pool = {n.node_id: n for n, _ in lexical}
        pool.update((n.node_id, n) for n in self.store.entity_matches(self.project_id, lookup, cap))
        ranked = []
        workspace_hash = fingerprint(snapshot) if snapshot is not None else None
        for node in pool.values():
            entities = self.store.entities_for_node(node.node_id)
            matched = [e.name for e in entities if e.name in terms or
                       (e.entity_type not in {'Class', 'Function', 'File'} and e.normalized_name in lookup)]
            trace = self._trace(node)
            raw = ranks.get(node.node_id)
            state, kind = assess(node, trace, snapshot, workspace_hash, contract)
            if kind == 'contract_acceptance' and not self.store.acceptance_source_matches(node):
                state = 'missing_source'
            info = dict(node_id=node.node_id, bm25=raw, exact_entities=len(matched), validity=state, kind=kind)
            # Exact identity precedes lexical strength. SQLite's smaller BM25 ranks first.
            # Evidence breaks lexical ties, then persistent time and ID make replay stable.
            key = (len(matched), -(raw or 0), state == 'current', node.created_at)
            item = RetrievedMemory(node, -(raw or 0), trace, matched,
                                   [{'type': e.entity_type, 'name': e.name} for e in entities], state, kind)
            ranked.append((key, item, info))
        ranked.sort(key=lambda row: row[1].node.node_id)
        ranked.sort(key=lambda row: row[0], reverse=True)
        selected, seen = [], {}
        for _, item, info in ranked:
            node = item.node
            key = (node.node_type, node.metadata.get('path'), node.metadata.get('after_hash'),
                   tuple(sorted(node.metadata.get('hashes', {}).items())), node.metadata.get('contract'),
                   node.metadata.get('command') if node.layer == 'L3' else node.content)
            reason = 'selected'
            if node.metadata.get('status') in {'cancelled', 'model_error'}:
                reason = 'ineligible_task'
            elif apply_policy and item.validity in {'stale', 'contract_changed', 'missing_source', 'uncheckable'}:
                reason = item.validity
            elif apply_policy and key in seen:
                reason = 'duplicate'
                info['same_as'] = seen[key]
            elif len(selected) >= limit:
                reason = 'limit'
            else:
                seen[key] = node.node_id
                selected.append(item)
            manifest['candidates'].append(dict(**info, decision=reason))
        manifest['status'] = 'ranked' if pool else 'no_candidates'
        return selected, manifest

    def _trace(self, root, max_nodes=20):
        result = [TraceStep(root.node_id, root.layer, root.node_type, root.content)]
        queue, visited = [root.node_id], {root.node_id}
        while queue and len(result) < max_nodes:
            for child, relation in self.store.outgoing(queue.pop(0)):
                if child.project_id != self.project_id or child.task_id != root.task_id:
                    continue
                if relation not in {'DERIVED_FROM', 'SUMMARIZES'} or child.node_id in visited:
                    continue
                result.append(TraceStep(child.node_id, child.layer, child.node_type, child.content, relation))
                visited.add(child.node_id)
                queue.append(child.node_id)
                if len(result) == max_nodes:
                    break
        return result


def assess(node, trace, snapshot, workspace_hash, contract):
    meta = node.metadata
    kind = meta.get('evidence_kind', {'code_change': 'observed_change', 'tool_failure': 'failed_attempt',
                                     'failed_command': 'failed_attempt'}.get(node.node_type, 'historical_record'))
    if not any(step.layer == 'L0' for step in trace):
        return 'missing_source', kind
    if meta.get('workspace_fingerprint'):
        if workspace_hash is None:
            return 'uncheckable', kind
        if meta['workspace_fingerprint'] != workspace_hash:
            return 'stale', kind
        if 'contract' in meta and contract != meta['contract']:
            return 'contract_changed', kind
        return 'current', kind
    hashes = meta.get('hashes', {})
    if meta.get('after_hash'):
        hashes = {meta.get('path'): meta['after_hash']}
    if hashes:
        if snapshot is None:
            return 'uncheckable', kind
        return ('current' if all(snapshot.get(p) == h for p, h in hashes.items()) else 'stale'), kind
    return 'historical', kind
