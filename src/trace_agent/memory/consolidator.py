from __future__ import annotations

import re
from typing import Any

from ..acceptance import fingerprint
from .models import Entity, MemoryEdge, MemoryNode
from .recorder import TaskTrace, utc_now
from .store import SQLiteMemoryStore


class MemoryConsolidator:
    def __init__(self, store: SQLiteMemoryStore) -> None:
        self.store = store

    def consolidate(self, trace: TaskTrace, status: str, evidence: dict | None = None) -> MemoryNode:
        events = self.store.task_nodes(trace.task_id, "L0")
        atomic_nodes: list[MemoryNode] = []
        touched_files: set[str] = set()
        commands: list[tuple[str, int | None]] = []

        for event in events:
            if event.node_type != "tool_result":
                continue
            metadata = event.metadata
            tool_name = metadata.get("tool_name", "")
            payload = metadata.get("result", {})
            ok = bool(payload.get("ok"))
            result = payload.get("result", {}) if ok else {}

            if tool_name in {"write_file", "replace_text"} and ok:
                path = str(result.get("path", ""))
                touched_files.add(path)
                before_hash = str(result.get("before_hash", ""))
                after_hash = str(result.get("after_hash", ""))
                diff = str(result.get("diff", ""))
                atomic = self._atomic(
                    trace,
                    event,
                    "code_change",
                    (
                        f"Changed {path} ({result.get('bytes_written', 0)} bytes). "
                        f"Hash {before_hash[:12] or 'unknown'} -> {after_hash[:12] or 'unknown'}. "
                        f"Diff: {diff[:500]}"
                    ).strip(),
                    1.0,
                    {
                        "verified": False,
                        "path": path,
                        "tool_name": tool_name,
                        "before_hash": before_hash,
                        "after_hash": after_hash,
                        "diff": diff,
                        "diff_truncated": bool(result.get("diff_truncated", False)),
                    },
                )
                self._link_entity(atomic, "File", path, "modified")
                for kind, name in re.findall(r"^\+\s*(?:async\s+)?(class|def)\s+(\w+)", diff, re.MULTILINE):
                    self._link_entity(atomic, "Class" if kind == "class" else "Function", name, "declares")
                prior = self.store.previous_change(atomic, before_hash)
                if prior and before_hash != after_hash:
                    self._edge(atomic.node_id, prior, "SUPERSEDES", trace.task_id)
                atomic_nodes.append(atomic)

            if tool_name == "run_command" and ok:
                command = str(result.get("command", ""))
                exit_code = result.get("exit_code")
                commands.append((command, exit_code))
                succeeded = exit_code == 0 and not result.get("timed_out")
                scope = {}
                verified_hashes = None
                if evidence is None:
                    verification = self._is_verification_command(command)
                else:
                    proofs = [item for item in evidence['verification_evidence'] if item['command'] == command
                              and item['step'] == metadata.get('step') and item.get('valid', True)]
                    verified_hashes = {p: h for item in proofs for p, h in item['hashes'].items()}
                    if any(item.get('scope') == 'workspace_tests' for item in proofs):
                        scope['workspace_fingerprint'] = evidence.get('workspace_fingerprint')
                    verification = bool(verified_hashes)
                stdout = str(result.get("stdout", "")).strip()
                stderr = str(result.get("stderr", "")).strip()
                summary = (stdout or stderr)[:500]
                node_type = "successful_command" if succeeded else "failed_command"
                atomic = self._atomic(
                    trace,
                    event,
                    node_type,
                    f"Command `{command}` exited with code {exit_code}. {summary}".strip(),
                    1.0,
                    {
                        "verified": succeeded,
                        "evidence_kind": "command_observation" if succeeded else "failed_attempt",
                        "hashes": verified_hashes or {}, **scope,
                        "command": command,
                        "exit_code": exit_code,
                        "verification_command": verification,
                    },
                )
                self._link_entity(atomic, "Command", command, "executed")
                if verification:
                    self._link_entity(atomic, "Test", command, "test_suite")
                if not succeeded and (stderr or stdout):
                    error_name = self._error_name(stderr or stdout)
                    self._link_entity(atomic, "Error", error_name, "produced")
                atomic_nodes.append(atomic)

                if succeeded and verification:
                    for change in atomic_nodes:
                        if change.node_type != "code_change":
                            continue
                        if verified_hashes is None or verified_hashes.get(change.metadata["path"]) == change.metadata["after_hash"]:
                            self._edge(atomic.node_id, change.node_id, "VERIFIES", trace.task_id)
                            self.store.mark_verified(change.node_id)

                    project_memory = MemoryNode(
                        node_id=f"l3:{atomic.node_id}:test-command",
                        project_id=trace.project_id,
                        task_id=trace.task_id,
                        layer="L3",
                        node_type="project_convention",
                        content=f"Previously observed project test command: {command}",
                        confidence=1.0,
                        created_at=utc_now(),
                        metadata={"verified": True, "command": command, "evidence_kind": "command_observation",
                                  "hashes": verified_hashes or {}, **scope},
                    )
                    self.store.put_node(project_memory)
                    self._edge(project_memory.node_id, atomic.node_id, "DERIVED_FROM", trace.task_id)
                    self._link_entity(project_memory, "Command", command, "test_command")

            if not ok:
                error = str(payload.get("error", "tool error"))
                atomic = self._atomic(
                    trace,
                    event,
                    "tool_failure",
                    f"{tool_name} failed: {error}",
                    1.0,
                    {"verified": True, "tool_name": tool_name, "error": error},
                )
                self._link_entity(atomic, "Error", self._error_name(error), "produced")
                atomic_nodes.append(atomic)

        command_text = ", ".join(f"{cmd} (exit {code})" for cmd, code in commands) or "none"
        file_text = ", ".join(sorted(touched_files)) or "none"
        provenance = dict(evidence_kind='task_history', hashes={n.metadata['path']: n.metadata['after_hash']
                          for n in atomic_nodes if n.node_type == 'code_change' and n.metadata.get('after_hash')})
        acceptance = (evidence or {}).get('acceptance', {})
        attempts = acceptance.get('attempts', [])
        if (status == 'completed' and acceptance.get('status') == 'accepted' and attempts
                and attempts[-1].get('valid') and attempts[-1].get('passed')):
            attempt = attempts[-1]
            provenance.update(evidence_kind='contract_acceptance', workspace_fingerprint=attempt['fingerprint'],
                              contract=fingerprint(acceptance['contract']), turn=attempt['turn'], step=attempt['step'],
                              attempt=len(attempts), final_event=trace.event_ids[-1])
        episode = MemoryNode(
            node_id=f"l2:{trace.task_id}:episode",
            project_id=trace.project_id,
            task_id=trace.task_id,
            layer="L2",
            node_type="task_episode",
            content=(
                f"Task: {trace.task} Status: {status}. "
                f"Modified files: {file_text}. Commands: {command_text}."
            ),
            confidence=1.0,
            created_at=utc_now(),
            metadata={
                "verified": (evidence["acceptance"]["status"] == "accepted" if evidence is not None
                             else any(code == 0 for _, code in commands)),
                "status": status,
                **provenance,
                "files": sorted(touched_files),
                "commands": [{"command": cmd, "exit_code": code} for cmd, code in commands],
            },
        )
        self.store.put_node(episode)
        for atomic in atomic_nodes:
            self._edge(episode.node_id, atomic.node_id, "SUMMARIZES", trace.task_id)
            self._edge(atomic.node_id, episode.node_id, "PART_OF", trace.task_id)
        for event in events:
            if event.node_type in {"user_task", "final_answer"}:
                self._edge(episode.node_id, event.node_id, "DERIVED_FROM", trace.task_id)
        for path in touched_files:
            self._link_entity(episode, "File", path, "touches")
        return episode

    def _atomic(
        self,
        trace: TaskTrace,
        source: MemoryNode,
        node_type: str,
        content: str,
        confidence: float,
        metadata: dict[str, Any],
    ) -> MemoryNode:
        index = len(self.store.task_nodes(trace.task_id, "L1")) + 1
        node = MemoryNode(
            node_id=f"l1:{trace.task_id}:{index:04d}:{node_type}",
            project_id=trace.project_id,
            task_id=trace.task_id,
            layer="L1",
            node_type=node_type,
            content=content,
            confidence=confidence,
            created_at=utc_now(),
            metadata=metadata,
        )
        self.store.put_node(node)
        self._edge(node.node_id, source.node_id, "DERIVED_FROM", trace.task_id)
        return node

    def _edge(self, source: str, target: str, relation: str, task_id: str) -> None:
        self.store.put_edge(MemoryEdge(source, target, relation, task_id, utc_now()))

    def _link_entity(self, node: MemoryNode, entity_type: str, name: str, role: str) -> None:
        if not name:
            return
        normalized = name.replace("\\", "/").strip()
        if entity_type not in {"Class", "Function", "File"}:
            normalized = normalized.casefold()
        entity = Entity(
            entity_id=self.store.entity_id(node.project_id, entity_type, normalized),
            project_id=node.project_id,
            entity_type=entity_type,
            name=name,
            normalized_name=normalized,
        )
        self.store.put_entity(entity)
        self.store.link_entity(node.node_id, entity.entity_id, role)

    @staticmethod
    def _is_verification_command(command: str) -> bool:
        lowered = command.casefold()
        return any(
            token in lowered
            for token in (
                "pytest",
                "unittest",
                "npm test",
                "npm run test",
                "cargo test",
                "go test",
                "build",
                "lint",
                "ruff",
                "mypy",
                "pyright",
                "compileall",
            )
        ) or bool(re.search(r"(?:^|\s)(?:python|python3|py)\s+[^\s]+\.py(?:\s|$)", lowered))

    @staticmethod
    def _error_name(text: str) -> str:
        match = re.search(r"([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception))", text)
        return match.group(1) if match else text.strip().splitlines()[0][:120]
