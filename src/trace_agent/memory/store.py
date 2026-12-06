from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Iterator

from .models import Entity, MemoryEdge, MemoryNode


class SQLiteMemoryStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._active = ContextVar("memory_connection", default=None)
        self._initialize()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        active = self._active.get()
        if active is not None:
            yield active
            return
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    @contextmanager
    def transaction(self, *, write=False):
        with self._connection() as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            token = self._active.set(connection)
            try:
                yield connection
            finally:
                self._active.reset(token)

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    project_id TEXT PRIMARY KEY,
                    workspace TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    task TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(project_id) REFERENCES projects(project_id)
                );
                CREATE TABLE IF NOT EXISTS nodes (
                    node_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    layer TEXT NOT NULL CHECK(layer IN ('L0', 'L1', 'L2', 'L3')),
                    node_type TEXT NOT NULL,
                    content TEXT NOT NULL,
                    status TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    created_at TEXT NOT NULL,
                    valid_from TEXT NOT NULL,
                    valid_to TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS edges (
                    source_id TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    relation TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    PRIMARY KEY(source_id, target_id, relation),
                    FOREIGN KEY(source_id) REFERENCES nodes(node_id),
                    FOREIGN KEY(target_id) REFERENCES nodes(node_id)
                );
                CREATE TABLE IF NOT EXISTS entities (
                    entity_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    entity_type TEXT NOT NULL,
                    name TEXT NOT NULL,
                    normalized_name TEXT NOT NULL,
                    UNIQUE(project_id, entity_type, normalized_name)
                );
                CREATE TABLE IF NOT EXISTS node_entities (
                    node_id TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    PRIMARY KEY(node_id, entity_id, role),
                    FOREIGN KEY(node_id) REFERENCES nodes(node_id),
                    FOREIGN KEY(entity_id) REFERENCES entities(entity_id)
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS nodes_fts USING fts5(
                    node_id UNINDEXED,
                    project_id UNINDEXED,
                    layer UNINDEXED,
                    content,
                    tokenize='unicode61'
                );
                CREATE INDEX IF NOT EXISTS idx_nodes_project_layer
                    ON nodes(project_id, layer, status);
                CREATE TABLE IF NOT EXISTS observation_blobs (
                    digest TEXT PRIMARY KEY, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS source_observations (
                    node_id TEXT PRIMARY KEY REFERENCES nodes(node_id),
                    digest TEXT NOT NULL REFERENCES observation_blobs(digest)
                );
                CREATE INDEX IF NOT EXISTS idx_entity_lookup ON entities(project_id, normalized_name);
                CREATE INDEX IF NOT EXISTS idx_entity_nodes ON node_entities(entity_id, node_id);
                CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source_id);
                CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target_id);
                """
            )

    def register_project(self, project_id: str, workspace: str, created_at: str) -> None:
        with self._connection() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO projects(project_id, workspace, created_at) VALUES (?, ?, ?)",
                (project_id, workspace, created_at),
            )

    def workspace_identity(self, workspace, created_at):
        import os
        path = str(workspace)
        with self.transaction(write=True) as db:
            # Case-insensitive mounts can expose multiple spellings of the same directory.
            # Only reuse another spelling if the filesystem confirms identity now.
            for row in db.execute("SELECT project_id,workspace FROM projects WHERE project_id LIKE 'project:v2:%'"):
                existing = Path(row['workspace'])
                if path.casefold() == str(existing).casefold():
                    try:
                        if workspace.samefile(existing):
                            return row['project_id']
                    except OSError:
                        pass
            digest = hashlib.sha256(os.fsencode(path)).hexdigest()
            identity = 'project:v2:' + digest
            self.register_project(identity, path, created_at)
            return identity

    def legacy_project(self, workspace):
        legacy_key = workspace.replace('\\', '/').casefold()
        legacy = 'project:' + hashlib.sha1(legacy_key.encode()).hexdigest()[:16]
        with self._connection() as db:
            if db.execute('SELECT 1 FROM projects WHERE project_id=?', (legacy,)).fetchone():
                return legacy
        return None

    def begin_task(self, task_id: str, project_id: str, task: str, started_at: str) -> None:
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO tasks(task_id, project_id, task, status, started_at) VALUES (?, ?, ?, 'running', ?)",
                (task_id, project_id, task, started_at),
            )

    def finish_task(self, task_id: str, status: str, finished_at: str) -> None:
        with self._connection() as connection:
            connection.execute(
                "UPDATE tasks SET status = ?, finished_at = ? WHERE task_id = ?",
                (status, finished_at, task_id),
            )

    def put_node(self, node: MemoryNode) -> None:
        values = (
            node.node_id,
            node.project_id,
            node.task_id,
            node.layer,
            node.node_type,
            node.content,
            node.status,
            node.confidence,
            node.created_at,
            node.valid_from,
            node.valid_to,
            node.version,
            json.dumps(node.metadata, ensure_ascii=False, sort_keys=True),
        )
        with self._connection() as connection:
            connection.execute(
                """INSERT OR REPLACE INTO nodes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                values,
            )
            connection.execute("DELETE FROM nodes_fts WHERE node_id = ?", (node.node_id,))
            connection.execute(
                "INSERT INTO nodes_fts(node_id, project_id, layer, content) VALUES (?, ?, ?, ?)",
                (node.node_id, node.project_id, node.layer, node.content),
            )

    def put_edge(self, edge: MemoryEdge) -> None:
        with self._connection() as connection:
            connection.execute(
                """INSERT OR IGNORE INTO edges
                (source_id, target_id, relation, task_id, created_at, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    edge.source_id,
                    edge.target_id,
                    edge.relation,
                    edge.task_id,
                    edge.created_at,
                    json.dumps(edge.metadata, ensure_ascii=False, sort_keys=True),
                ),
            )

    def mark_verified(self, node_id: str) -> None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT metadata_json FROM nodes WHERE node_id = ?", (node_id,)
            ).fetchone()
            if row is None:
                raise KeyError(node_id)
            metadata = json.loads(row["metadata_json"])
            metadata["verified"] = True
            connection.execute(
                "UPDATE nodes SET metadata_json = ? WHERE node_id = ?",
                (json.dumps(metadata, ensure_ascii=False, sort_keys=True), node_id),
            )

    def put_entity(self, entity: Entity) -> None:
        with self._connection() as connection:
            connection.execute(
                """INSERT OR IGNORE INTO entities
                (entity_id, project_id, entity_type, name, normalized_name)
                VALUES (?, ?, ?, ?, ?)""",
                (
                    entity.entity_id,
                    entity.project_id,
                    entity.entity_type,
                    entity.name,
                    entity.normalized_name,
                ),
            )

    def link_entity(self, node_id: str, entity_id: str, role: str) -> None:
        with self._connection() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO node_entities(node_id, entity_id, role) VALUES (?, ?, ?)",
                (node_id, entity_id, role),
            )

    def get_node(self, node_id: str) -> MemoryNode:
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM nodes WHERE node_id = ?", (node_id,)).fetchone()
        if row is None:
            raise KeyError(node_id)
        return self._row_to_node(row)

    def task_nodes(self, task_id: str, layer: str | None = None) -> list[MemoryNode]:
        query = "SELECT * FROM nodes WHERE task_id = ?"
        values: list[str] = [task_id]
        if layer:
            query += " AND layer = ?"
            values.append(layer)
        query += " ORDER BY rowid"
        with self._connection() as connection:
            rows = connection.execute(query, values).fetchall()
        return [self._row_to_node(row) for row in rows]

    def outgoing(self, node_id: str) -> list[tuple[MemoryNode, str]]:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT n.*, e.relation FROM edges e
                JOIN nodes n ON n.node_id = e.target_id
                WHERE e.source_id = ? ORDER BY n.layer, n.node_id""",
                (node_id,),
            ).fetchall()
        return [(self._row_to_node(row), row["relation"]) for row in rows]

    def search(self, project_id: str, fts_query: str, limit: int = 20) -> list[tuple[MemoryNode, float]]:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT n.*, bm25(nodes_fts) AS rank
                FROM nodes_fts JOIN nodes n ON n.node_id = nodes_fts.node_id
                WHERE nodes_fts MATCH ? AND nodes_fts.project_id = ? AND n.project_id = nodes_fts.project_id
                  AND n.layer IN ('L1', 'L2', 'L3') AND n.status = 'active'
                ORDER BY rank, n.node_id LIMIT ?""",
                (fts_query, project_id, limit),
            ).fetchall()
        return [(self._row_to_node(row), float(row["rank"])) for row in rows]

    def entity_matches(self, project_id, terms, limit):
        marks = ','.join('?' for _ in terms)
        with self._connection() as db:
            rows = db.execute(f"""SELECT n.*, count(DISTINCT e.normalized_name) AS matches
                FROM entities e JOIN node_entities ne USING(entity_id) JOIN nodes n USING(node_id)
                WHERE e.project_id=? AND n.project_id=? AND e.normalized_name IN ({marks})
                AND n.layer != 'L0' AND n.status='active' GROUP BY n.node_id
                ORDER BY matches DESC, n.created_at DESC, n.node_id LIMIT ?""",
                (project_id, project_id, *terms, limit)).fetchall()
        return [self._row_to_node(r) for r in rows]

    def acceptance_source_matches(self, node):
        from ..acceptance import fingerprint
        meta = node.metadata
        with self._connection() as db:
            row = db.execute("""SELECT n.metadata_json FROM nodes n JOIN edges e ON n.node_id=e.target_id
                WHERE e.source_id=? AND e.relation='DERIVED_FROM' AND n.node_id=? AND n.project_id=?
                AND n.task_id=? AND n.layer='L0' AND n.node_type='final_answer'""",
                (node.node_id, meta.get('final_event'), node.project_id, node.task_id)).fetchone()
        if row:
            data = json.loads(row[0])
            acceptance = data.get('acceptance', {})
            attempts = acceptance.get('attempts', [])
            if attempts and data.get('status') == 'completed' and acceptance.get('status') == 'accepted':
                last = attempts[-1]
                return (last.get('source') == 'runtime_contract' and last.get('valid') and last.get('passed')
                        and meta.get('attempt') == len(attempts) and meta.get('turn') == last.get('turn')
                        and meta.get('step') == last.get('step') and meta.get('workspace_fingerprint') == last.get('fingerprint')
                        and meta.get('contract') == fingerprint(acceptance.get('contract', {})))
        return False

    def previous_change(self, node, before_hash):
        if not before_hash:
            return None
        with self._connection() as db:
            row = db.execute("""SELECT node_id FROM nodes WHERE project_id=? AND node_type='code_change'
                AND node_id!=? AND json_extract(metadata_json,'$.path')=?
                AND json_extract(metadata_json,'$.after_hash')=? ORDER BY created_at DESC,node_id LIMIT 1""",
                (node.project_id, node.node_id, node.metadata['path'], before_hash)).fetchone()
        return row[0] if row else None

    def attach_observation(self, node_id, digest, text):
        if hashlib.sha256(text.encode()).hexdigest() != digest:
            raise ValueError('observation digest mismatch')
        with self._connection() as db:
            db.execute('INSERT OR IGNORE INTO observation_blobs VALUES (?,?)', (digest, text))
            db.execute('INSERT INTO source_observations VALUES (?,?)', (node_id, digest))

    def original_intact(self, node_id):
        with self._connection() as db:
            row = db.execute('SELECT digest,body FROM source_observations JOIN observation_blobs USING(digest) '
                             'WHERE node_id=?', (node_id,)).fetchone()
        return bool(row and hashlib.sha256(row['body'].encode()).hexdigest() == row['digest'])

    def source_page(self, project_id, ref, offset, length):
        if type(offset) is not int or offset < 0 or type(length) is not int or not 1 <= length <= 4000:
            raise ValueError('invalid source page bounds')
        original = ref.startswith('original:')
        node_id = ref.removeprefix('original:')
        with self._connection() as db:
            if original:
                source = """SELECT b.body AS body,NULL AS digest FROM nodes n JOIN source_observations s USING(node_id)
                    JOIN observation_blobs b USING(digest) WHERE n.node_id=? AND n.project_id=? AND n.layer='L0'"""
            else:
                source = """SELECT json_object('type',n.node_type,'content',n.content,'metadata',json(n.metadata_json))
                    AS body,s.digest FROM nodes n LEFT JOIN source_observations s USING(node_id)
                    WHERE n.node_id=? AND n.project_id=? AND n.layer='L0'"""
            row = db.execute(f'SELECT substr(body,?,?) AS page,digest FROM ({source})',
                             (offset+1, length+1, node_id, project_id)).fetchone()
        if row is None:
            raise ValueError('unknown source reference')
        page = row['page']
        result = dict(ref=ref, offset=offset, content=page[:length], next_offset=offset+length if len(page)>length else None)
        if row['digest']:
            result.update(original_ref='original:'+node_id, sha256=row['digest'])
        return result

    def storage_report(self, project_id, *, audit=False):
        with self._connection() as db:
            layers = {r['layer']: dict(nodes=r['n'], payload_bytes=r['bytes']) for r in db.execute(
                """SELECT layer,count(*) n,sum(length(CAST(content AS blob))+
                   length(CAST(metadata_json AS blob))) bytes FROM nodes WHERE project_id=? GROUP BY layer""",
                (project_id,))}
            report = dict(database_bytes=self.path.stat().st_size, layers=layers,
                          rebuildable=['nodes_fts'], retention='preserve originals and edges')
            report['archive_bytes'] = db.execute("""SELECT coalesce(sum(length(CAST(body AS blob))),0)
                FROM observation_blobs WHERE digest IN (SELECT digest FROM source_observations
                JOIN nodes USING(node_id) WHERE project_id=?)""", (project_id,)).fetchone()[0]
            if audit:
                report['broken_acceptance_refs'] = sum(not self.acceptance_source_matches(self._row_to_node(row))
                    for row in db.execute("SELECT * FROM nodes WHERE project_id=? AND json_extract(metadata_json,'$.evidence_kind')='contract_acceptance'", (project_id,)))
                report['damaged_archives'] = sum(hashlib.sha256(r[1].encode()).hexdigest() != r[0]
                    for r in db.execute("""SELECT digest, body FROM observation_blobs WHERE digest IN
                      (SELECT digest FROM source_observations JOIN nodes USING(node_id) WHERE project_id=?)""", (project_id,)))
                report['broken_verification_edges'] = db.execute("""SELECT count(*) FROM edges e
                    JOIN nodes proof ON proof.node_id=e.source_id JOIN nodes change ON change.node_id=e.target_id
                    WHERE proof.project_id=? AND e.relation='VERIFIES' AND (proof.project_id!=change.project_id
                    OR proof.task_id!=change.task_id OR proof.node_type!='successful_command'
                    OR change.node_type!='code_change' OR json_extract(proof.metadata_json,'$.exit_code') IS NOT 0
                    OR (EXISTS (SELECT 1 FROM json_each(proof.metadata_json,'$.hashes')) AND NOT EXISTS
                    (SELECT 1 FROM json_each(proof.metadata_json,'$.hashes') WHERE key=json_extract(change.metadata_json,'$.path')
                    AND value=json_extract(change.metadata_json,'$.after_hash'))))""", (project_id,)).fetchone()[0]
                report['unarchived_originals'] = db.execute("""SELECT count(*) FROM nodes n WHERE project_id=?
                    AND node_type='tool_result' AND json_type(metadata_json,'$.result.result.observation_ref')='text'
                    AND NOT EXISTS (SELECT 1 FROM source_observations WHERE node_id=n.node_id)""", (project_id,)).fetchone()[0]
                report['foreign_key_errors'] = len(db.execute('PRAGMA foreign_key_check').fetchall())
                report['cross_project_edges'] = db.execute("""SELECT count(*) FROM edges e
                    JOIN nodes s ON s.node_id=e.source_id JOIN nodes t ON t.node_id=e.target_id
                    WHERE s.project_id=? AND t.project_id!=s.project_id""", (project_id,)).fetchone()[0]
                report['missing_sources'] = db.execute("""SELECT count(*) FROM nodes n WHERE n.project_id=?
                    AND n.layer!='L0' AND NOT EXISTS (SELECT 1 FROM edges e JOIN nodes t ON e.target_id=t.node_id
                    WHERE e.source_id=n.node_id AND e.relation IN ('DERIVED_FROM','SUMMARIZES')
                    AND t.project_id=n.project_id)""", (project_id,)).fetchone()[0]
        return report

    def entities_for_node(self, node_id: str) -> list[Entity]:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT e.* FROM node_entities ne JOIN entities e ON e.entity_id = ne.entity_id
                JOIN nodes n ON n.node_id=ne.node_id AND n.project_id=e.project_id
                WHERE ne.node_id = ? ORDER BY e.entity_type, e.name""",
                (node_id,),
            ).fetchall()
        return [Entity(**dict(row)) for row in rows]

    @staticmethod
    def entity_id(project_id: str, entity_type: str, normalized_name: str) -> str:
        digest = hashlib.sha1(
            f"{project_id}\0{entity_type}\0{normalized_name}".encode("utf-8")
        ).hexdigest()[:16]
        return f"entity:{entity_type}:{digest}"

    @staticmethod
    def _row_to_node(row: sqlite3.Row) -> MemoryNode:
        return MemoryNode(
            node_id=row["node_id"],
            project_id=row["project_id"],
            task_id=row["task_id"],
            layer=row["layer"],
            node_type=row["node_type"],
            content=row["content"],
            status=row["status"],
            confidence=float(row["confidence"]),
            created_at=row["created_at"],
            valid_from=row["valid_from"],
            valid_to=row["valid_to"],
            version=int(row["version"]),
            metadata=json.loads(row["metadata_json"]),
        )
