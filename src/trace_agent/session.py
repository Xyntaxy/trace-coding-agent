from __future__ import annotations

import json
import threading
import uuid
from dataclasses import asdict
from time import perf_counter
from typing import Any, Callable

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

    def send(self, task: str, *, contract: TaskContract | None = None) -> AgentResult:
        if not self._send_lock.acquire(blocking=False):
            raise RuntimeError("agent session already has a running turn")
        try:
            return self._send(task, contract)
        finally:
            self._send_lock.release()

    def _send(self, task: str, contract: TaskContract | None) -> AgentResult:
        if self.closed:
            raise RuntimeError("agent session is closed")
        if len(self.report_history) >= self.max_history_turns:
            raise RuntimeError('session history capacity reached; start another session (history retained)')
        if not task.strip():
            raise ValueError("task must not be empty")

        if contract is not None and self._workspace is None:
            raise ValueError("an explicit contract requires a filesystem workspace")
        self.turn_count += 1
        self._cancel_requested.clear()
        started_at = utc_timestamp()
        executions: list[ToolExecution] = []
        retrieved_memories: list[str] = []
        memory_evidence: list[dict[str, Any]] = []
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
        if self.memory:
            self.memory.begin_task(task)
            if hasattr(self.memory, 'retrieve_with_trace'):
                recalled, self._retrieval_trace = self.memory.retrieve_with_trace(task, snapshot=current, contract=contract_id)
            else:
                recalled = self.memory.retrieve(task)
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
        user_index = len(self.messages)
        self.messages.append({"role": "user", "content": task})
        self.trace(f"[USER] {len(task)} characters")

        if run and len(run.attempts) >= run.contract.max_attempts:
            run.state = "failed"
            return self._reject_contract(task, 0, started_at, executions, retrieved_memories, memory_evidence)
        for step in range(1, self.max_steps + 1):
            if self._cancel_requested.is_set():
                return self._cancel_result(
                    task, step - 1, started_at, executions, retrieved_memories, memory_evidence
                )
            self.trace(f"\n[STEP {step}]")
            if step > 1:
                current, error = RuntimeState.workspace_snapshot(self._workspace)
                self._turn_changes.update(runtime.reconcile(current, error, step))
            excluded = {}
            if step > 1 and self._retrieval_trace:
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
            self.messages.append(assistant_message)

            if not message.tool_calls:
                answer = message.content or "Task finished without a final message."
                # Inspect again after inference; tools are not the only source of edits.
                current, error = RuntimeState.workspace_snapshot(self._workspace)
                self._turn_changes.update(runtime.reconcile(current, error, step))
                if self._cancel_requested.is_set():
                    return self._cancel_result(task, step, started_at, executions, retrieved_memories, memory_evidence)
                if run:
                    self._check_contract(run, step)
                    if self._cancel_requested.is_set():
                        run.state = "pending"
                        return self._cancel_result(task, step, started_at, executions, retrieved_memories, memory_evidence)
                    if run.state != "accepted":
                        if len(run.attempts) >= run.contract.max_attempts:
                            return self._reject_contract(task, step, started_at, executions,
                                                         retrieved_memories, memory_evidence)
                        self.messages.append({"role": "system", "content": "Task acceptance failed: " + run.reason})
                        continue
                elif runtime.workspace_dirty:
                    reminder = (
                        "Runtime verification required: files were modified at step "
                        f"{runtime.last_mutation_step}, but no successful test, build, lint, "
                        "type-check, compile, or relevant program run has verified the changes. "
                        "Use run_command to verify the workspace before finishing."
                    )
                    self.trace(f"[VERIFICATION REQUIRED]\n{reminder}")
                    self.messages.append({"role": "system", "content": reminder})
                    continue
                self.trace(f"[FINAL] {len(answer)} characters")
                return self._finish_result(
                    task, answer, step, "completed", started_at, executions,
                    retrieved_memories, memory_evidence,
                )

            for index, call in enumerate(message.tool_calls):
                if self._cancel_requested.is_set():
                    for pending in message.tool_calls[index:]:
                        self.messages.append({"role": "tool", "tool_call_id": pending.id,
                                              "content": '{"ok":false,"error":"Cancelled before execution"}'})
                    return self._cancel_result(
                        task, step, started_at, executions, retrieved_memories, memory_evidence
                    )
                self.trace(f"[TOOL CALL] {call.function.name} at step {step}")
                call_event_id = ""
                if self.memory:
                    call_event_id = self.memory.record_tool_call(
                        step, call.id, call.function.name, call.function.arguments
                    )
                tool_started_at = utc_timestamp()
                tool_started = perf_counter()
                before, before_error = RuntimeState.workspace_snapshot(self._workspace)
                self._turn_changes.update(runtime.reconcile(before, before_error, step))
                result = self._execute_tool(call.function.name, call.function.arguments)
                after, after_error = RuntimeState.workspace_snapshot(self._workspace)
                changed_paths = runtime.reconcile(after, after_error, step)
                self._turn_changes.update(changed_paths)
                duration_ms = round((perf_counter() - tool_started) * 1000, 3)
                tool_finished_at = utc_timestamp()
                result = runtime.observe(
                    step, call.function.name, call.function.arguments, result, changed_paths,
                    turn=self.turn_count, cwd=str(self._workspace or ""),
                )
                executions.append(
                    self._tool_execution(
                        step, call.id, call.function.name, call.function.arguments, result,
                        tool_started_at, tool_finished_at, duration_ms,
                    )
                )
                self.trace(f"[TOOL RESULT] {call.function.name} ok={executions[-1].ok} bytes={len(result.encode())}")
                if self.memory:
                    self.memory.record_tool_result(
                        step,
                        call.id,
                        call.function.name,
                        result,
                        call_event_id,
                    )
                self.messages.append({"role": "tool", "tool_call_id": call.id, "content": result})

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
        if self.memory:
            finish_report = getattr(self.memory, "finish_report", None)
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
