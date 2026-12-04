from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Callable

from ..observations import capacity_setting
from ..runtime import RuntimeState, TaskReport

from .consolidator import MemoryConsolidator
from .models import RetrievedMemory
from .recorder import TaskTrace, TraceRecorder, utc_now
from .retriever import MemoryRetriever
from .store import SQLiteMemoryStore


class MemoryService:
    """Fault-tolerant facade used by the agent runtime."""

    def __init__(
        self,
        workspace: str | Path,
        database: str | Path | None = None,
        mode: str = "full",
        trace: Callable[[str], None] = print,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.mode = mode
        self.observations = None
        self.warn_bytes = capacity_setting('TRACE_MEMORY_WARN_BYTES', 256 * 1024**2)
        self.trace_output = trace
        db_path = Path(database) if database else self.workspace / ".trace-agent" / "memory.db"
        self.store = SQLiteMemoryStore(db_path)
        self.legacy_project_id = self.store.legacy_project(str(self.workspace))
        if self.legacy_project_id:
            self.trace_output('[MEMORY IDENTITY] legacy history retained for explicit ownership review')
        self.project_id = self.store.workspace_identity(self.workspace, utc_now())
        self.recorder = TraceRecorder(self.store, self.project_id)
        self.consolidator = MemoryConsolidator(self.store)
        self.retriever = MemoryRetriever(self.store, self.project_id)
        self.current: TaskTrace | None = None

    def begin_task(self, task: str) -> str:
        task_id = f"task-{uuid.uuid4().hex[:12]}"
        try:
            with self.store.transaction(write=True):
                self.current = self.recorder.begin(task_id, task)
            self.trace_output(f"[MEMORY TASK] {task_id}")
            return task_id
        except Exception as exc:
            self.current = None
            self.trace_output(f"[MEMORY WARNING] task start failed: {exc}")
            return ""

    def retrieve(self, task: str, limit: int = 5) -> list[RetrievedMemory]:
        if self.mode != 'full':
            return []
        snapshot, _ = RuntimeState.workspace_snapshot(self.workspace)
        return self.retrieve_with_trace(task, limit, snapshot=snapshot)[0]

    def retrieve_with_trace(self, task, limit=5, *, snapshot, contract=None):
        if self.mode != 'full':
            return [], dict(status='disabled', candidates=[])
        try:
            with self.store.transaction():
                return self.retriever.query_with_trace(task, limit, snapshot=snapshot, contract=contract)
        except Exception as exc:
            self.trace_output(f"[MEMORY WARNING] retrieval failed: {type(exc).__name__}")
            return [], dict(status='error', candidates=[])

    def read_source(self, ref, offset=0, length=1000):
        """Page only a persisted L0 record owned by this workspace."""
        return self.store.source_page(self.project_id, ref, offset, length)

    def record_tool_call(self, step: int, call_id: str, name: str, arguments: str) -> str:
        if self.current is None:
            return ""
        try:
            return self.recorder.tool_call(self.current, step, call_id, name, arguments)
        except Exception as exc:
            self.trace_output(f"[MEMORY WARNING] tool call record failed: {exc}")
            return ""

    def record_tool_result(
        self, step: int, call_id: str, name: str, result: str, call_event_id: str
    ) -> None:
        if self.current is None:
            return
        try:
            with self.store.transaction(write=True):
                node_id = self.recorder.tool_result(self.current, step, call_id, name, result, call_event_id)
            payload = self.store.get_node(node_id).metadata['result']
            details = payload.get('result') if isinstance(payload, dict) else None
            if self.observations and isinstance(details, dict) and details.get('observation_ref'):
                ref = details['observation_ref']
                self.store.attach_observation(node_id, ref, self.observations.original(ref))
            self.trace_output(f"[MEMORY WRITTEN] {node_id}")
        except Exception as exc:
            self.trace_output(f"[MEMORY WARNING] tool result record failed: {exc}")

    def finish_report(self, report: TaskReport) -> None:
        self.finish_task(report.answer, report.status, evidence={
            "session_id": report.session_id, "turn": report.turn, "workspace_fingerprint": report.workspace_fingerprint,
            "acceptance": report.acceptance, "verification_status": report.verification_status,
            "verification_evidence": [item for item in report.verification_evidence if item["turn"] == report.turn],
        })

    def finish_task(self, answer: str, status: str, *, evidence: dict[str, Any] | None = None) -> None:
        if self.current is None:
            return
        current = self.current
        try:
            with self.store.transaction(write=True):
                self.recorder.final(current, answer, status, evidence)
                self.store.finish_task(current.task_id, status, utc_now())
            if self.mode == 'full':
                episode = self.consolidate_task(current.task_id)
                if episode:
                    self.trace_output(f"[MEMORY CONSOLIDATED] {episode.node_id}")
                else:
                    self.trace_output(f"[MEMORY NOT PROMOTED] {current.task_id} status={status}; L0 evidence retained")
        except Exception as exc:
            self.trace_output(f"[MEMORY WARNING] task finalization failed: {exc}")
        finally:
            self.current = None
        try:
            if self.store.path.stat().st_size >= self.warn_bytes:
                self.trace_output('[MEMORY CAPACITY] database warning threshold reached; evidence retained')
        except OSError:
            self.trace_output('[MEMORY WARNING] database size unavailable')

    def consolidate_task(self, task_id):
        """Idempotently derive a finished task from its durable L0 events (also after a failed write)."""
        if self.mode != 'full':
            return None
        with self.store.transaction(write=True):
            events = self.store.task_nodes(task_id, 'L0')
            if (not events or any(e.project_id != self.project_id for e in events)
                    or events[0].node_type != 'user_task' or events[-1].node_type != 'final_answer'):
                return None
            final = events[-1].metadata
            status = final['status']
            if status not in {'completed', 'step_limit'}:
                return None
            existing = self.store.task_nodes(task_id, 'L2')
            if existing:
                return existing[0]
            trace = TaskTrace(task_id, self.project_id, events[0].content, [e.node_id for e in events])
            return self.consolidator.consolidate(trace, status, final if 'acceptance' in final else None)
