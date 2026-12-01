from __future__ import annotations

import json
import hashlib
import platform
import re
import shlex
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol


SYSTEM_PROMPT = """You are a coding agent working inside a local project workspace.
Inspect relevant files before editing. Use tools to make real changes and run an appropriate
test or command after changing code. Treat tool errors as observations and recover when possible.
When the task is complete, give a concise summary of changes and verification. Do not claim a
command succeeded unless its tool result says exit_code is 0. Refer to workspace files using
relative paths only; do not invent absolute paths or clickable file links."""


def system_prompt() -> str:
    system = platform.system()
    if system == "Windows":
        shell_guidance = (
            "The run_command tool uses Windows cmd.exe. Use Windows commands such as dir, "
            "where, and type; do not use Unix-only commands such as pwd, find, sed, or head."
        )
    else:
        shell_guidance = f"The run_command tool runs on {system}. Use commands valid for that platform."
    return f"{SYSTEM_PROMPT}\n{shell_guidance}"


@dataclass(frozen=True)
class ToolExecution:
    step: int
    call_id: str
    name: str
    arguments: dict[str, Any]
    ok: bool
    result: dict[str, Any]
    error: str | None = None
    started_at: str = ""
    finished_at: str = ""
    duration_ms: float = 0.0


@dataclass(frozen=True)
class TaskReport:
    session_id: str
    turn: int
    task: str
    status: str
    answer: str
    steps: int
    started_at: str
    finished_at: str
    tool_executions: tuple[ToolExecution, ...] = ()
    changed_files: tuple[str, ...] = ()
    verification_commands: tuple[str, ...] = ()
    retrieved_memories: tuple[str, ...] = ()
    memory_evidence: tuple[dict[str, Any], ...] = ()
    verification_status: str = "not_required"
    verification_evidence: tuple[dict[str, Any], ...] = ()
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "turn": self.turn,
            "task": self.task,
            "status": self.status,
            "answer": self.answer,
            "steps": self.steps,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "tool_executions": [
                {
                    "step": item.step,
                    "call_id": item.call_id,
                    "name": item.name,
                    "arguments": item.arguments,
                    "ok": item.ok,
                    "result": item.result,
                    "error": item.error,
                    "started_at": item.started_at,
                    "finished_at": item.finished_at,
                    "duration_ms": item.duration_ms,
                }
                for item in self.tool_executions
            ],
            "changed_files": list(self.changed_files),
            "verification_commands": list(self.verification_commands),
            "retrieved_memories": list(self.retrieved_memories),
            "memory_evidence": list(self.memory_evidence),
            "verification_status": self.verification_status,
            "verification_evidence": list(self.verification_evidence),
            "file_diffs": self.file_diffs(),
            "error": self.error,
        }

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)

    def file_diffs(self) -> list[dict[str, Any]]:
        grouped: dict[str, dict[str, Any]] = {}
        for execution in self.tool_executions:
            path = str(execution.result.get("path", ""))
            diff = str(execution.result.get("diff", ""))
            if not path or not diff:
                continue
            item = grouped.setdefault(
                path, {"path": path, "diffs": [], "additions": 0, "deletions": 0}
            )
            item["diffs"].append(diff)
            for line in diff.splitlines():
                if line.startswith("+") and not line.startswith("+++"):
                    item["additions"] += 1
                elif line.startswith("-") and not line.startswith("---"):
                    item["deletions"] += 1
        return [
            {
                "path": item["path"],
                "diff": "\n".join(item["diffs"]),
                "additions": item["additions"],
                "deletions": item["deletions"],
            }
            for item in grouped.values()
        ]


@dataclass(frozen=True)
class AgentResult:
    answer: str
    steps: int
    stopped_by_limit: bool = False
    failed: bool = False
    cancelled: bool = False
    report: TaskReport | None = None


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def summarize_model_error(exc: Exception, step: int) -> str:
    detail = str(exc)
    match = re.search(r"(?:Error code:|HTTP)\s*(\d{3})", detail, re.IGNORECASE)
    status = match.group(1) if match else None
    reasons = {
        "502": "the upstream model gateway returned an invalid response",
        "503": "the upstream model service is unavailable",
        "504": "the upstream model gateway timed out",
        "524": "the upstream model did not respond before the gateway timeout",
        "429": "the model service rate limit was reached",
        "401": "the API credentials were rejected",
        "403": "the API request was not authorized",
    }
    if status:
        reason = reasons.get(status, "the model service returned an HTTP error")
        return f"Model request failed at step {step}: HTTP {status}; {reason}."
    return f"Model request failed at step {step}: {type(exc).__name__}: {detail[:240]}"


@dataclass
class RuntimeState:
    workspace_dirty: bool = False
    last_mutation_step: int | None = None
    last_verification_step: int | None = None
    last_failed_signature: str | None = None
    consecutive_failure_count: int = 0
    pending_files: set[str] = field(default_factory=set)
    changed_files: set[str] = field(default_factory=set)
    verified_files: set[str] = field(default_factory=set)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    verification_failed: bool = False
    snapshot: dict[str, str] | None = None
    snapshot_error: bool = False

    @staticmethod
    def workspace_snapshot(workspace: Path | None) -> tuple[dict[str, str] | None, bool]:
        if workspace is None:
            return None, False
        ignored = {".git", ".trace-agent", ".venv", "venv", "node_modules",
                   "__pycache__", ".pytest_cache", ".pytest-tmp"}
        result: dict[str, str] = {}
        try:
            for path in workspace.rglob("*"):
                relative = path.relative_to(workspace)
                if any(part in ignored for part in relative.parts):
                    continue
                if path.is_symlink():
                    result[relative.as_posix()] = "symlink:" + str(path.readlink())
                elif path.is_file():
                    result[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            return None, True
        return result, False

    def reconcile(self, current: dict[str, str] | None, error: bool = False, step: int = 0) -> set[str]:
        if error:
            self.snapshot_error = True
            self.workspace_dirty = True
            return set()
        if current is None:
            return set()
        changed = {path for path in self.snapshot.keys() | current.keys()
                   if self.snapshot.get(path) != current.get(path)} if self.snapshot is not None else set()
        if changed:
            self.mutate(changed, step)
        self.snapshot = current
        return changed

    def mutate(self, paths: set[str], step: int) -> None:
        self.pending_files.update(paths)
        self.changed_files.update(paths)
        self.verified_files.difference_update(paths)
        self.workspace_dirty = True
        self.verification_failed = False
        self.last_mutation_step = step

    @property
    def verification_status(self) -> str:
        if self.snapshot_error:
            return "unverified"
        if self.verification_failed and self.pending_files:
            return "failed"
        if self.pending_files:
            return "partial" if self.verified_files else "unverified"
        return "verified" if self.verified_files else "not_required"

    def observe(self, step: int, tool_name: str, arguments_json: str, result_json: str,
                changed_paths: set[str] | None = None) -> str:
        try:
            payload = json.loads(result_json)
        except json.JSONDecodeError:
            self.last_failed_signature = None
            self.consecutive_failure_count = 0
            return result_json
        if changed_paths:
            self.mutate(changed_paths, step)
        if not payload.get("ok"):
            signature = self._failure_signature(tool_name, arguments_json, payload)
            if signature == self.last_failed_signature:
                self.consecutive_failure_count += 1
            else:
                self.last_failed_signature = signature
                self.consecutive_failure_count = 1
            if self.consecutive_failure_count >= 3:
                payload["runtime_warning"] = (
                    "RepeatedActionWarning: this same action has failed "
                    f"{self.consecutive_failure_count} consecutive times. Inspect the workspace "
                    "or choose a different approach instead of repeating it."
                )
                return json.dumps(payload, ensure_ascii=False)
            return result_json
        self.last_failed_signature = None
        self.consecutive_failure_count = 0
        result = payload.get("result", {})
        if tool_name in {"write_file", "replace_text"} and result.get("changed", True):
            path = str(result.get("path", ""))
            if path:
                self.mutate({path}, step)
        if tool_name == "run_command":
            command = str(result.get("command", ""))
            scope, paths = self._verification_scope(command)
            if scope and self.pending_files:
                if result.get("exit_code") != 0:
                    self.verification_failed = True
                elif not changed_paths and not self.snapshot_error:
                    covered = self.pending_files.copy() if scope == "workspace_tests" else self.pending_files & paths
                    if covered:
                        self.pending_files.difference_update(covered)
                        self.verified_files.update(covered)
                        self.last_verification_step = step
                        self.verification_failed = False
                        self.evidence.append({"command": command, "scope": scope,
                                              "files": sorted(covered),
                                              "hashes": {p: self.snapshot.get(p) for p in sorted(covered)}
                                              if self.snapshot is not None else {}})
        self.workspace_dirty = bool(self.pending_files) or self.snapshot_error
        return result_json

    @staticmethod
    def _failure_signature(tool_name: str, arguments_json: str, payload: dict[str, Any]) -> str:
        try:
            arguments = json.loads(arguments_json or "{}")
            canonical_arguments = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
        except json.JSONDecodeError:
            canonical_arguments = arguments_json.strip()
        error = " ".join(str(payload.get("error", "")).casefold().split())
        return f"{tool_name}\0{canonical_arguments}\0{error}"

    @staticmethod
    def _is_verification_command(command: str) -> bool:
        return RuntimeState._verification_scope(command)[0] is not None

    @staticmethod
    def _verification_scope(command: str) -> tuple[str | None, set[str]]:
        # Reject shell composites, redirection and arbitrary wrappers. They can write after checking.
        if re.search(r"[;&|><`\n\r]", command):
            return None, set()
        try:
            args = shlex.split(command, posix=False)
        except ValueError:
            return None, set()
        args = [arg.strip('"\'') for arg in args]
        if not args:
            return None, set()
        executable = Path(args[0]).name.casefold()
        if executable in {"python", "python3", "py", "python.exe", "py.exe"} or executable.startswith("python3."):
            if len(args) < 3 or args[1] != "-m":
                return None, set()
            args = args[2:]
        name = args[0].casefold()
        if name in {"pytest", "pytest.exe", "unittest"}:
            targets = [arg for arg in args[1:] if not arg.startswith("-")]
            return ("workspace_tests", set()) if not targets else ("targeted_tests", set())
        if name == "compileall":
            paths = {arg.replace("\\", "/") for arg in args[1:] if not arg.startswith("-")}
            return ("syntax", paths) if paths else (None, set())
        return None, set()


class AgentMemory(Protocol):
    def begin_task(self, task: str) -> str: ...
    def retrieve(self, task: str, limit: int = 5) -> list[Any]: ...
    def record_tool_call(self, step: int, call_id: str, name: str, arguments: str) -> str: ...
    def record_tool_result(
        self, step: int, call_id: str, name: str, result: str, call_event_id: str
    ) -> None: ...
    def finish_task(self, answer: str, status: str) -> None: ...
