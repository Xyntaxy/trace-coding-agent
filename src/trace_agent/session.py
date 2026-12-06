from __future__ import annotations

import json
import threading
import uuid
from contextlib import nullcontext
from dataclasses import asdict
from time import perf_counter
from typing import Any, Callable

from . import checkpoint
from .acceptance import ContractRun, TaskContract, fingerprint
from .context import ContextBudget, ContextError, RecallCandidate, build_context
from .observations import ObservationStore, capacity_setting, compact
from .memory.retriever import assess
from .llm import ModelClient, ModelUsage
from .runtime import (
    AgentMemory,
    AgentResult,
    RuntimeState,
    TaskReport,
    ToolExecution,
    system_prompt,
    summarize_model_error,
    utc_timestamp,
)
from .tools import TOOL_SCHEMAS, ToolRouter


class AgentSession:
    """A process-lifetime coding session that preserves short-term conversation context."""

    def __init__(
        self,
        client: ModelClient,
        router: ToolRouter,
        max_steps: int = 20,
        trace: Callable[[str], None] = print,
        memory: AgentMemory | None = None,
        session_id: str | None = None,
        context_budget: ContextBudget | None = None,
    ) -> None:
        self.client = client
        self.router = router
        provider_budget = getattr(client, 'context_budget', None)
        if context_budget and provider_budget and context_budget != provider_budget:
            raise ValueError('session and provider context budgets must match')
        self.context_budget = context_budget or provider_budget or ContextBudget()
        self.observations = getattr(getattr(router, 'runtime', None), 'observations', None) or ObservationStore()
        self._journal = None
        self._pause_requested = threading.Event()
        self._active_turn = None
        self._unfinished_id = None
        self.checkpoint_id = None
        self._context_steps: list[dict] = []
        self.max_steps = max_steps
        self.trace = trace
        self.memory = memory
        if hasattr(memory, 'read_source'):
            memory.observations = self.observations
            self.observations.source_reader = memory.read_source
        self.max_history_turns = capacity_setting('TRACE_HISTORY_MAX_TURNS', 1024)
        self._retrieval_trace = {}
        self.session_id = session_id or f"session-{uuid.uuid4().hex[:12]}"
        self.messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt()},
        ]
        self.turn_count = 0
        self.closed = False
        self.last_report: TaskReport | None = None
        self.report_history: list[TaskReport] = []
        self._cancel_requested = threading.Event()
        self._send_lock = threading.Lock()
        self.runtime = RuntimeState()
        self._turn_changes: set[str] = set()
        self._turn_model_usage: list[ModelUsage | None] = []
        self._contract_run: ContractRun | None = None
        self._workspace = getattr(getattr(router, "runtime", None), "workspace", None)
        initial, error = RuntimeState.workspace_snapshot(self._workspace)
        self.runtime.reconcile(initial, error)

    def send(self, task: str, *, contract: TaskContract | None = None, checkpoint_id: str | None = None) -> AgentResult:
        if not self._send_lock.acquire(blocking=False):
            raise RuntimeError("agent session already has a running turn")
        try:
            if self._unfinished_id:
                raise checkpoint.CheckpointError('resume the unfinished checkpoint first')
            if checkpoint_id is None:
                self.checkpoint_id = None
                return self._send(task, contract)
            self._journal = checkpoint.Journal(self._workspace, checkpoint_id)
            with self._journal.writer():
                if self._journal.path.exists():
                    raise checkpoint.CheckpointError('checkpoint ID already exists; use resume')
                self._check_provider()
                self.checkpoint_id = checkpoint_id
                self._journal.check_text(task)
                if contract:
                    self._journal.check_text(compact(asdict(contract)))
                self._pause_requested.clear()
                return self._send(task, contract)
        finally:
            self._journal = None
            self.observations.before_save = None
            self._send_lock.release()

    def _send(self, task: str, contract: TaskContract | None) -> AgentResult:
        if self.closed:
            raise RuntimeError("agent session is closed")
        if self.turn_count >= self.max_history_turns:
            raise RuntimeError('session history capacity reached; start another session (history retained)')
        if not task.strip():
            raise ValueError("task must not be empty")

        if contract is not None and self._workspace is None:
            raise ValueError("an explicit contract requires a filesystem workspace")
        self.turn_count += 1
        self._cancel_requested.clear()
        started_at = utc_timestamp()
        executions: list[ToolExecution] = []
        runtime = self.runtime
        self._turn_changes = set()
        self._turn_model_usage.clear()
        current, error = RuntimeState.workspace_snapshot(self._workspace)
        self._turn_changes.update(runtime.reconcile(current, error))
        previous = self._contract_run
        continuing = previous and previous.state != "accepted" and previous.contract == contract
        if contract is not None and not continuing:
            if error or current is None:
                raise RuntimeError("cannot establish task baseline")
            self._contract_run = ContractRun(contract, task, current.copy())
        elif self._contract_run and self._contract_run.state == "accepted":
            self._contract_run = None
        run = self._contract_run
        self._context_steps = []
        contract_id = fingerprint(asdict(run.contract)) if run else None
        self._retrieval_trace = {}
        recalled = []
        transaction = self.memory.store.transaction(write=True) if self.memory and self._journal else nullcontext()
        with transaction as db:
            if self.memory:
                self.memory.begin_task(task)
                if hasattr(self.memory, 'retrieve_with_trace'):
                    recalled, self._retrieval_trace = self.memory.retrieve_with_trace(task, snapshot=current, contract=contract_id)
                else:
                    recalled = self.memory.retrieve(task)
            user_index = len(self.messages)
            self.messages.append({"role": "user", "content": task})
            self.trace(f"[USER] {len(task)} characters")
            self._active_turn = dict(task=task, started=started_at, executions=executions, records=[],
                                     index=user_index, recalled=recalled)
            initial_error = None
            try:
                self._save('ready', 0, transaction=db)
            except checkpoint.CheckpointError as exc:
                # Commit a refusal together with its memory task before returning the error.
                if not self._journal or not self._journal.revision:
                    raise
                initial_error = exc
        if initial_error:
            raise initial_error
        if self._journal and db is not None:
            self.trace(f'[CHECKPOINT] ready step=0 rev={self._journal.revision}')
        return self._drive(0)

    def _drive(self, used, phase='ready', inflight=None):
        turn = self._active_turn
        task, started_at, executions = turn['task'], turn['started'], turn['executions']
        user_index, recalled = turn['index'], turn['recalled']
        runtime = self.runtime
        current = runtime.snapshot
        run = self._contract_run
        contract_id = fingerprint(asdict(run.contract)) if run else None
        retrieved_memories, memory_evidence = [], []
        if recalled:
            retrieved_memories = [item.as_context() for item in recalled]
            memory_evidence = [
                item.as_evidence()
                if hasattr(item, "as_evidence")
                else {
                    "node_id": "unknown",
                    "layer": "unknown",
                    "node_type": "memory",
                    "content": item.as_context(),
                    "score": 0.0,
                    "verified": False,
                    "entities": [],
                    "trace": [],
                }
                for item in recalled
            ]
        candidates = [RecallCandidate.from_evidence(text, evidence)
                      for text, evidence in zip(retrieved_memories, memory_evidence, strict=True)]
        contract_text = ''
        if run:
            contract_text = ("Caller task contract: " + run.contract.describe() +
                             ". The runtime independently checks acceptance when you return a final answer.")
            if run.goal != task:
                contract_text += " Original task: " + run.goal
        if phase == 'accepted' and run.state == 'accepted':
            return self._finish_result(task, self.messages[-1].get('content') or 'Task finished.', used,
                'completed', started_at, executions, retrieved_memories, memory_evidence)
        if phase == 'tools_ready':
            stop = self._execute_group(inflight['assistant'], used)
            if stop:
                return self._group_stop(stop, task, used, started_at, executions, retrieved_memories, memory_evidence)
        if phase == 'model_started':
            self._turn_model_usage.append(None)
            self.messages.append({'role':'system','content':'Prior inference was interrupted. Its budget slot is consumed.'})
            self._save('ready', used)
        if run and len(run.attempts) >= run.contract.max_attempts:
            run.state = "failed"
            return self._reject_contract(task, used, started_at, executions, retrieved_memories, memory_evidence)
        for step in range(used + 1, self.max_steps + 1):
            if self._pause_requested.is_set() and self._journal:
                self._save('paused', step-1)
                raise checkpoint.Paused(self._journal.task_id)
            if self._cancel_requested.is_set():
                return self._cancel_result(
                    task, step - 1, started_at, executions, retrieved_memories, memory_evidence
                )
            self.trace(f"\n[STEP {step}]")
            if step > 1:
                current, error = RuntimeState.workspace_snapshot(self._workspace)
                self._turn_changes.update(runtime.reconcile(current, error, step))
            excluded = {}
            if self._retrieval_trace:
                workspace_hash = fingerprint(current) if current is not None else None
                for rank, item in enumerate(recalled):
                    validity, _ = assess(item.node, item.trace, current, workspace_hash, contract_id)
                    if validity != item.validity:
                        excluded[rank] = validity
            try:
                messages, manifest = build_context(
                    self.messages, user_index, contract_text, self._context_state(run),
                    candidates, TOOL_SCHEMAS, self.context_budget, self.observations, excluded=excluded,
                )
            except ContextError as exc:
                self._context_steps.append({**exc.manifest, "step": step})
                self.trace(f"[CONTEXT STOP] {exc}")
                return self._finish_result(task, str(exc), step-1, exc.status, started_at, executions,
                                           retrieved_memories, memory_evidence, failed=True, error=str(exc))
            except OSError as exc:
                reason = "Cannot store the historical observation: " + type(exc).__name__
                self._context_steps.append(dict(step=step, sent=False, reason=reason))
                return self._finish_result(task, reason, step-1, 'context_storage_error', started_at,
                                           executions, retrieved_memories, memory_evidence, failed=True, error=reason)
            manifest.update(step=step, sent=True)
            self._context_steps.append(manifest)
            self._save('model_started', step)
            try:
                message = self.client.complete(messages, TOOL_SCHEMAS)
            except Exception as exc:
                self._turn_model_usage.append(None)
                answer = summarize_model_error(exc, step)
                self.messages.append({"role": "assistant", "content": answer})
                self.trace(f"[MODEL ERROR] step {step}, {type(exc).__name__}")
                return self._finish_result(
                    task, answer, step, "model_error", started_at, executions,
                    retrieved_memories, memory_evidence, failed=True,
                    error=f"{type(exc).__name__}: {exc}",
                )

            self._turn_model_usage.append(getattr(message, "usage", None))
            usage = self._turn_model_usage[-1]
            if usage and usage.prompt_tokens is not None:
                manifest.update(actual_prompt_tokens=usage.prompt_tokens,
                                actual_minus_estimate=usage.prompt_tokens-manifest['estimated_input'])
            if getattr(message, 'output_truncated', False):
                manifest['finish_reason'] = 'length'
                reason = 'Model reached its output limit before completing the response.'
                self.messages.append({'role': 'system', 'content': reason})
                return self._finish_result(task, reason, step, 'model_output_limit', started_at, executions,
                                           retrieved_memories, memory_evidence, failed=True, error=reason)
            assistant_message = message.model_dump(exclude_none=True)
            if self._journal:
                try:
                    self._journal.check_text(compact(assistant_message))
                except checkpoint.CheckpointError:
                    self._journal.block(step, 'sensitive model response', self.max_steps)
                    raise
            self.messages.append(assistant_message)

            if not message.tool_calls:
                answer = message.content or "Task finished without a final message."
                # Inspect again after inference; tools are not the only source of edits.
                current, error = RuntimeState.workspace_snapshot(self._workspace)
                self._turn_changes.update(runtime.reconcile(current, error, step))
                if self._cancel_requested.is_set():
                    return self._cancel_result(task, step, started_at, executions, retrieved_memories, memory_evidence)
                if run:
                    self._save('checking', step)
                    self._check_contract(run, step)
                    if self._cancel_requested.is_set():
                        run.state = "pending"
                        return self._cancel_result(task, step, started_at, executions, retrieved_memories, memory_evidence)
                    if run.state != "accepted":
                        if len(run.attempts) >= run.contract.max_attempts:
                            return self._reject_contract(task, step, started_at, executions,
                                                         retrieved_memories, memory_evidence)
                        self.messages.append({"role": "system", "content": "Task acceptance failed: " + run.reason})
                        self._save('ready', step)
                        continue
                    self._save('accepted', step)
                elif runtime.workspace_dirty:
                    reminder = (
                        "Runtime verification required: files were modified at step "
                        f"{runtime.last_mutation_step}, but no successful test, build, lint, "
                        "type-check, compile, or relevant program run has verified the changes. "
                        "Use run_command to verify the workspace before finishing."
                    )
                    self.trace(f"[VERIFICATION REQUIRED]\n{reminder}")
                    self.messages.append({"role": "system", "content": reminder})
                    self._save('ready', step)
                    continue
                self.trace(f"[FINAL] {len(answer)} characters")
                return self._finish_result(
                    task, answer, step, "completed", started_at, executions,
                    retrieved_memories, memory_evidence,
                )

            assistant = len(self.messages)-1
            if self._journal and not checkpoint.valid_calls(assistant_message):
                return self._finish_result(task, 'Invalid tool declarations', step, 'context_protocol_error',
                    started_at, executions, retrieved_memories, memory_evidence, failed=True)
            self._save('tools_ready', step, {'assistant':assistant})
            stop = self._execute_group(assistant, step)
            if stop:
                return self._group_stop(stop, task, step, started_at, executions, retrieved_memories, memory_evidence)

        answer = f"Stopped after reaching the {self.max_steps}-step runtime limit."
        self.messages.append({"role": "assistant", "content": answer})
        self.trace(f"[STOPPED]\n{answer}")
        return self._finish_result(
            task,
            answer,
            self.max_steps,
            "step_limit",
            started_at,
            executions,
            retrieved_memories,
            memory_evidence,
            stopped_by_limit=True,
        )

    def _execute_group(self, assistant, step):
        calls = self.messages[assistant]['tool_calls']
        runtime = self.runtime
        executions = self._active_turn['executions']
        resolved = len(self.messages)-assistant-1
        for index in range(resolved, len(calls)):
            call = calls[index]
            call_id, name, arguments = call['id'], call['function']['name'], call['function']['arguments']
            cancelled = self._cancel_requested.is_set()
            if cancelled or (self._journal and len(executions) >= self._journal.tool_limit):
                reason = 'Cancelled before execution' if cancelled else 'Tool budget exhausted before execution'
                for pending in calls[index:]:
                    self.messages.append({"role": "tool", "tool_call_id": pending['id'],
                                          "content": json.dumps(dict(ok=False,error=reason))})
                return 'cancelled' if cancelled else 'tool_limit'
            self.trace(f"[TOOL CALL] {name} at step {step}")
            self._save('tool_started', step, {'assistant':assistant,'ordinal':index,'id':call_id,'name':name})
            call_event_id = ""
            if self.memory:
                call_event_id = self.memory.record_tool_call(
                    step, call_id, name, arguments
                )
            tool_started_at = utc_timestamp()
            tool_started = perf_counter()
            before, before_error = RuntimeState.workspace_snapshot(self._workspace)
            self._turn_changes.update(runtime.reconcile(before, before_error, step))
            result = self._execute_tool(name, arguments)
            after, after_error = RuntimeState.workspace_snapshot(self._workspace)
            changed_paths = runtime.reconcile(after, after_error, step)
            self._turn_changes.update(changed_paths)
            duration_ms = round((perf_counter() - tool_started) * 1000, 3)
            tool_finished_at = utc_timestamp()
            result = runtime.observe(
                step, name, arguments, result, changed_paths,
                turn=self.turn_count, cwd=str(self._workspace or ""),
            )
            executions.append(
                self._tool_execution(
                    step, call_id, name, arguments, result,
                    tool_started_at, tool_finished_at, duration_ms,
                )
            )
            self.trace(f"[TOOL RESULT] {name} ok={executions[-1].ok} bytes={len(result.encode())}")
            if self._journal:
                self._journal.check_text(result)
            if self.memory:
                self.memory.record_tool_result(
                    step,
                    call_id,
                    name,
                    result,
                    call_event_id,
                )
            self.messages.append({"role": "tool", "tool_call_id": call_id, "content": result})
            if self._journal:
                self._active_turn['records'].append(dict(step=step, assistant=assistant, ordinal=index,
                    result=len(self.messages)-1, started_at=tool_started_at, finished_at=tool_finished_at,
                    duration_ms=duration_ms, source=self.memory.current.event_ids[-1] if self.memory else None))
            self._save('tools_ready' if index+1 < len(calls) else 'ready', step,
                       {'assistant':assistant} if index+1 < len(calls) else None)

        return False

    def _group_stop(self, stop, task, step, started_at, executions, retrieved_memories, memory_evidence):
        if stop == 'cancelled':
            return self._cancel_result(task, step, started_at, executions, retrieved_memories, memory_evidence)
        answer = 'Stopped after exhausting the task tool-call budget.'
        self.messages.append(dict(role='assistant', content=answer))
        return self._finish_result(task, answer, step, stop, started_at, executions, retrieved_memories,
                                   memory_evidence, stopped_by_limit=True)

    def _check_provider(self):
        key = getattr(getattr(self.client,'client',None),'api_key',None)
        self._journal.check_text = lambda text: checkpoint.safe_text(text,key)
        self.observations.before_save = self._journal.check_text
        if self.memory and not hasattr(self.memory,'store'):
            raise checkpoint.CheckpointError('checkpoint requires SQLite-backed memory or memory off')
        if getattr(getattr(self.client, 'client', None), 'max_retries', 0) != 0:
            raise checkpoint.CheckpointError('checkpointed inference requires OPENAI_MAX_RETRIES=0')

    def _save(self, phase, step, inflight=None, *, transaction=None):
        if self._journal:
            try:
                state = checkpoint.snapshot(self, phase, step, inflight)
                self._journal.save(phase, step, state, transaction=transaction)
            except checkpoint.CheckpointError as exc:
                initial = dict(session=self.session_id, turn=self.turn_count)
                if self.memory and self.memory.current:
                    initial['memory'] = dict(task=self.memory.current.task_id, project=self.memory.project_id,
                                             path=str(self.memory.store.path.resolve()))
                self._journal.block(step, str(exc), self.max_steps, transaction=transaction, initial=initial)
                self._unfinished_id = self._journal.task_id
                raise
            self._unfinished_id = self._journal.task_id
            if transaction is None:
                self.trace(f'[CHECKPOINT] {phase} step={step} rev={self._journal.revision}')

    def request_pause(self):
        if not self._journal or not self._send_lock.locked():
            return False
        self._pause_requested.set()
        return True

    def resume(self, task_id):
        if not self._send_lock.acquire(blocking=False):
            raise checkpoint.CheckpointError('session busy')
        try:
            if self.closed or (self.turn_count and self._unfinished_id != task_id):
                raise checkpoint.CheckpointError('resume requires a fresh session or its own interrupted turn')
            self._journal = checkpoint.Journal(self._workspace, task_id)
            with self._journal.writer():
                data = self._journal.load()
                phase, step = data['phase'], data['step']
                if phase in {'terminal','tool_started','checking','blocked'}:
                    raise checkpoint.CheckpointError(f'cannot resume at {phase}; inspect checkpoint')
                self._check_provider()
                try:
                    checkpoint.restore(self, data)
                except (KeyError, ValueError, TypeError, IndexError, OSError) as exc:
                    raise checkpoint.CheckpointError('invalid checkpoint state or missing evidence') from exc
                self._unfinished_id = self.checkpoint_id = task_id
                self._pause_requested.clear()
                self._cancel_requested.clear()
                current, error = RuntimeState.workspace_snapshot(self._workspace)
                if error or current is None:
                    raise checkpoint.CheckpointError('workspace snapshot unavailable')
                changed = self.runtime.reconcile(current, step=step)
                self._turn_changes.update(changed)
                run = self._contract_run
                if changed and run:
                    for attempt in run.attempts:
                        if attempt.get('fingerprint') != fingerprint(current):
                            attempt['valid'] = False
                    if run.state == 'accepted':
                        run.state, run.reason = 'pending', 'Workspace changed since acceptance.'
                if changed and phase == 'tools_ready':
                    # The unsent suffix was planned against another workspace version.
                    cursor = data['state']['inflight']['assistant']
                    calls = self.messages[cursor]['tool_calls']
                    for call in calls[len(self.messages)-cursor-1:]:
                        self.messages.append(dict(role='tool',tool_call_id=call['id'],
                            content='{"ok":false,"error":"Skipped before execution: workspace changed"}'))
                    phase = 'ready'
                return self._drive(step,phase,data['state']['inflight'])
        finally:
            self._journal = None
            self.observations.before_save = None
            self._send_lock.release()

    def _context_state(self, run):
        state = {}
        rt = self.runtime
        if rt.changed_files or rt.snapshot_error:
            state.update(changed=sorted(rt.changed_files), pending=sorted(rt.pending_files),
                         verification=rt.verification_status, snapshot_error=rt.snapshot_error)
            # Keep the latest evidence reference per file and validity, including invalidations.
            proofs = {}
            for item in rt.evidence:
                for path in item['files']:
                    proofs[(path, item['valid'])] = dict(path=path, turn=item['turn'], step=item['step'],
                        scope=item['scope'], hash=item['hashes'].get(path), valid=item['valid'])
            if proofs:
                state['evidence'] = list(proofs.values())
        if run and run.attempts:
            state.update(attempts_used=len(run.attempts), last_acceptance=run.state,
                         last_feedback=run.reason)
        return state

    def _execute_tool(self, name: str, arguments: str) -> str:
        run = self._contract_run
        if run and run.contract.kind == "read_only" and name in {"run_command", "write_file", "replace_text"}:
            return json.dumps({"ok": False, "error": "tool disallowed by read-only contract"})
        if run and name in {"write_file", "replace_text"}:
            try:
                path = json.loads(arguments)["path"]
            except (ValueError, TypeError, KeyError):
                path = None
            if path not in run.contract.allowed_files:
                return json.dumps({"ok": False, "error": "path outside contract write scope"})
        return self.router.execute(name, arguments)

    def _check_contract(self, run: ContractRun, step: int) -> None:
        runtime = self.runtime
        before = runtime.snapshot or {}
        if runtime.snapshot_error:
            record = dict(turn=self.turn_count, step=step, passed=False, valid=False,
                          output="Cannot verify workspace snapshot", check_type="snapshot", source="runtime_contract")
            run.attempts.append(record)
        else:
            try:
                record = run.evaluate(self._workspace, before, step, self.turn_count, runtime.pending_files)
            except (OSError, RuntimeError) as exc:
                record = dict(turn=self.turn_count, step=step, source="runtime_contract", check_type="error",
                              cwd=str(self._workspace), passed=False, valid=False, exit_code=None, timed_out=False,
                              output=f"Cannot complete acceptance check: {exc}", fingerprint=fingerprint(before))
                run.attempts.append(record)
        after, error = RuntimeState.workspace_snapshot(self._workspace)
        changed = runtime.reconcile(after, error, step)
        self._turn_changes.update(changed)
        if error or changed:
            record.update(passed=False, output="Workspace changed during acceptance or could not be read. " +
                          record["output"])
        run.state = "accepted" if record["passed"] else "failed"
        record["valid"] = record["passed"]
        run.reason = record.get("error") or record["output"][-3000:] or ("Check passed" if record["passed"] else "Check failed")
        if record.get("timed_out"):
            run.reason = "Acceptance check timed out. " + run.reason
        self.trace(f"[ACCEPTANCE {run.state.upper()}] step {step}, attempt {len(run.attempts)}")
        if record["passed"] and run.contract.kind != "read_only":
            covered = set(record["files"]) | runtime.pending_files
            runtime.record_check(record["command"], "task_acceptance", covered, step, self.turn_count,
                                 str(self._workspace), record["output"])

    def _reject_contract(self, task, step, started_at, executions, retrieved_memories, memory_evidence):
        answer = "Acceptance attempt budget exhausted. " + self._contract_run.reason
        self.messages.append({"role": "assistant", "content": answer})
        return self._finish_result(task, answer, step, "acceptance_failed", started_at, executions,
                                   retrieved_memories, memory_evidence, failed=True)

    def _cancel_result(
        self,
        task: str,
        steps: int,
        started_at: str,
        executions: list[ToolExecution],
        retrieved_memories: list[str],
        memory_evidence: list[dict[str, Any]],
    ) -> AgentResult:
        answer = "Task cancelled by the user."
        self.messages.append({"role": "assistant", "content": answer})
        self.trace(f"[CANCELLED]\n{answer}")
        return self._finish_result(
            task,
            answer,
            steps,
            "cancelled",
            started_at,
            executions,
            retrieved_memories,
            memory_evidence,
            cancelled=True,
        )

    def _finish_result(
        self,
        task: str,
        answer: str,
        steps: int,
        status: str,
        started_at: str,
        executions: list[ToolExecution],
        retrieved_memories: list[str],
        memory_evidence: list[dict[str, Any]],
        *,
        failed: bool = False,
        stopped_by_limit: bool = False,
        cancelled: bool = False,
        error: str | None = None,
    ) -> AgentResult:
        current, snapshot_error = RuntimeState.workspace_snapshot(self._workspace)
        changed = self.runtime.reconcile(current, snapshot_error, steps)
        self._turn_changes.update(changed)
        if status == "completed" and (changed or snapshot_error):
            status, failed = "verification_invalidated", True
            answer = "Workspace changed or became unreadable before the task report was finalized."
            self.messages.append({"role": "system", "content": answer})
            if self._contract_run:
                self._contract_run.state = "pending"
                self._contract_run.reason = answer
                self._contract_run.attempts[-1]["valid"] = False
        changed_files = tuple(
            dict.fromkeys(
                path
                for item in executions
                for path in (
                    [item.result["path"]] if item.ok and item.name in {"write_file", "replace_text"}
                    and item.result.get("changed", True) and item.result.get("path") else []
                )
            )
        )
        # Include command-side writes, deletions and renames observed during this turn.
        changed_files = tuple(dict.fromkeys((*changed_files, *sorted(self._turn_changes))))
        verification_commands = tuple(
            item.result["command"]
            for item in executions
            if item.ok
            and item.name == "run_command"
            and any(e.get("valid") and e.get("turn") == self.turn_count and e["step"] == item.step
                    and e["command"] == item.result.get("command") for e in self.runtime.evidence)
        )
        verification_status = self.runtime.verification_status
        run = self._contract_run
        if run:
            if (status != "acceptance_failed" and run.state == "failed" and
                    run.attempts[-1].get("fingerprint") != fingerprint(self.runtime.snapshot or {})):
                run.state = "pending"
            acceptance = run.report()
            current_hash = fingerprint(self.runtime.snapshot or {})
            for attempt in acceptance["attempts"]:
                attempt["valid"] = bool(attempt["valid"] and not self.runtime.snapshot_error
                                        and current_hash == attempt.get("fingerprint"))
        else:
            acceptance = {"status": "unspecified", "reason": "No caller-defined task acceptance criteria."}
        report = TaskReport(
            session_id=self.session_id,
            turn=self.turn_count,
            task=task,
            status=status,
            answer=answer,
            steps=steps,
            started_at=started_at,
            finished_at=utc_timestamp(),
            tool_executions=tuple(executions),
            changed_files=changed_files,
            verification_commands=verification_commands,
            retrieved_memories=tuple(retrieved_memories),
            memory_evidence=tuple(memory_evidence),
            verification_status=verification_status,
            acceptance=acceptance,
            model_usage=tuple(self._turn_model_usage),
            context_steps=tuple(self._context_steps),
            retrieval_trace=self._retrieval_trace,
            workspace_fingerprint=fingerprint(current) if current is not None and not snapshot_error else None,
            verification_evidence=tuple(
                {**item, "files": active, "hashes": {p: item["hashes"].get(p) for p in active}}
                for item in self.runtime.evidence
                if item.get("valid", True) and (active := [p for p in item["files"]
                               if p in self.runtime.verified_files
                               and (self.runtime.snapshot is None
                                    or self.runtime.snapshot.get(p) == item["hashes"].get(p))])
            ),
            error=error,
        )
        if self._journal:
            memory_task = getattr(getattr(self.memory, 'current', None), 'task_id', None)
            terminal = dict(status=status, verification=verification_status, acceptance=acceptance['status'],
                reason=status, session=self.session_id, turn=self.turn_count, memory_task=memory_task,
                task_digest=checkpoint.digest(task), contract_hash=fingerprint(asdict(run.contract)) if run else None,
                workspace_fingerprint=report.workspace_fingerprint, pending=sorted(self.runtime.pending_files),
                attempts=[{k: a.get(k) for k in ('step','turn','passed','valid','fingerprint','timed_out')}
                          for a in acceptance.get('attempts',[])],
                tool_results=[dict(id=e.call_id, name=e.name, ok=e.ok, timed_out=e.result.get('timed_out',False))
                              for e in executions],
                budget=dict(max_steps=self.max_steps, remaining=self.max_steps-len(self._turn_model_usage),
                            attempts_used=len(run.attempts) if run else 0, tool_limit=self._journal.tool_limit,
                            tools_started=len(executions), retries=0))
            transaction = self.memory.store.transaction(write=True) if self.memory else nullcontext()
            with transaction as db:
                if self.memory:
                    self.memory.finish_report(report)
                    row = db.execute('SELECT status FROM tasks WHERE task_id=?', (memory_task,)).fetchone()
                    if not row or row[0] != status:
                        raise checkpoint.CheckpointError('memory finalization incomplete')
                self._journal.save('terminal', steps, terminal, transaction=db)
            self._unfinished_id = None
        elif self.memory:
            finish_report = getattr(self.memory, 'finish_report', None)
            if finish_report is None:
                self.memory.finish_task(answer, status)
            else:
                finish_report(report)
        self.last_report = report
        self.report_history.append(report)
        if len(self.report_history) == self.max_history_turns:
            self.trace('[HISTORY CAPACITY] turn limit reached; session history retained')
        return AgentResult(
            answer=answer,
            steps=steps,
            stopped_by_limit=stopped_by_limit,
            failed=failed,
            cancelled=cancelled,
            report=report,
        )

    def request_cancel(self) -> bool:
        if self.closed:
            return False
        self._cancel_requested.set()
        return True

    @staticmethod
    def _tool_execution(
        step: int,
        call_id: str,
        name: str,
        arguments_json: str,
        result_json: str,
        started_at: str,
        finished_at: str,
        duration_ms: float,
    ) -> ToolExecution:
        try:
            arguments = json.loads(arguments_json or "{}")
        except json.JSONDecodeError:
            arguments = {"raw": arguments_json}
        try:
            payload = json.loads(result_json)
        except json.JSONDecodeError:
            payload = {"ok": False, "error": "tool returned invalid JSON", "raw": result_json}
        result = payload.get("result")
        if not isinstance(result, dict):
            result = {}
        return ToolExecution(
            step=step,
            call_id=call_id,
            name=name,
            arguments=arguments if isinstance(arguments, dict) else {"value": arguments},
            ok=bool(payload.get("ok")),
            result=result,
            error=str(payload["error"]) if payload.get("error") is not None else None,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=duration_ms,
        )

    def storage_report(self, *, audit=False):
        result = dict(turns=len(self.report_history), max_turns=self.max_history_turns,
                      messages_bytes=len(compact(self.messages).encode()),
                      reports_bytes=sum(len(r.to_json(indent=None).encode()) for r in self.report_history),
                      observation_bytes=self.observations.used_bytes, observation_limit=self.observations.max_bytes,
                      pool_bytes=self.observations.pool_bytes(), pool_limit=self.observations.pool_limit)
        if hasattr(self.memory, 'store'):
            result['memory'] = self.memory.store.storage_report(self.memory.project_id, audit=audit)
            result['memory']['warn_bytes'] = self.memory.warn_bytes
        return result

    def clear_context(self) -> None:
        self.messages = [{"role": "system", "content": system_prompt()}]

    def close(self) -> None:
        self.closed = True

    def history(self) -> list[dict[str, Any]]:
        return [dict(message) for message in self.messages]

    def reports(self) -> list[TaskReport]:
        return list(self.report_history)
