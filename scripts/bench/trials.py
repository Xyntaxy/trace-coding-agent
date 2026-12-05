"""Paired execution paths using the project's model, tools, context, gate and contract."""

import json
import time
from contextlib import nullcontext
from unittest.mock import patch

from trace_agent import AgentSession, TaskContract
from trace_agent.acceptance import fingerprint
from trace_agent.runtime import RuntimeState
from trace_agent.context import ContextBudget, ContextError, estimate
from trace_agent.llm import ModelMessage
from trace_agent.memory import MemoryService
from trace_agent.runtime import system_prompt
from trace_agent.tools import TOOL_SCHEMAS, ToolRouter, ToolRuntime
from memory_replay import action
from .fixtures import CATALOG, PILOT, contract_for, materialize, score


class Script:
    """Common mock policy. Its next action depends on the actual messages received."""

    def __init__(self, task_id):
        self.task_id = task_id

    def complete(self, messages, tools):
        task = self.task_id
        last = messages[-1]
        feedback = any("Task acceptance failed:" in (m.get("content") or "") for m in messages)
        if task in ("calculator", "order"):
            path = "calculator.py" if task == "calculator" else "pricing.py"
            if last["role"] == "user":
                content = (
                    "def divide(a,b):\n    return a / b\n"
                    if task == "calculator"
                    else "def discounted_price(price, rate):\n    return round(price*(1-rate), 2)\n"
                )
                return action("write_file", path=path, content=content)
            if "verification required:" in (last.get("content") or ""):
                return action("run_command", command=f"python -m compileall -q {path}")
            if feedback and last["role"] == "system":
                if task == "calculator":
                    return action(
                        "write_file",
                        path=path,
                        content="def divide(a,b):\n    if any(type(n) not in (float,int) for n in (a,b)): raise TypeError\n    return a/b\n",
                    )
                fix = action(
                    "write_file",
                    path=path,
                    content='from decimal import Decimal, ROUND_HALF_UP\ndef discounted_price(price, discount_rate):\n    return float((Decimal(str(price))*(1-Decimal(str(discount_rate)))).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))\n',
                )
                more = action("replace_text", path="order.py", old_text="prices[:1]", new_text="prices")
                return ModelMessage(tool_calls=fix.tool_calls + more.tool_calls)
            return ModelMessage(content="Ready to finish.")
        if last["role"] == "user":
            if task == "diagnostics":
                return action("read_file", path="build-1.log")
            hint = any(
                "location=old.txt" in (m.get("content") or "") and "[RETRIEVED" in m["content"]
                for m in messages
            )
            return action("read_file", path="old.txt" if hint else "registry.py")
        if last["role"] == "tool":
            data = json.loads(last["content"]).get("result", {})
            path = data.get("path")
            if path == "build-1.log":
                return action("read_file", path="build-2.log")
            if path == "build-2.log":
                lines = []
                for m in messages:
                    if m["role"] == "tool":
                        text = json.loads(m["content"]).get("result", {}).get("content", "")
                        lines.extend(line for line in text.splitlines() if ": error " in line)
                return action("write_file", path="answer.txt", content="\n".join(lines))
            if path == "registry.py":
                return action("read_file", path=data["content"].split("=")[1])
            if path in ("old.txt", "new.txt"):
                return action("write_file", path="answer.txt", content=data["content"])
        return ModelMessage(content="Ready to finish.")


class ResourceLimit(Exception):
    pass


class TrialRouter(ToolRouter):
    def __init__(self, workspace, allowed, limit, live):
        super().__init__(ToolRuntime(workspace))
        self.allowed, self.limit, self.live = allowed, limit, live
        self.count = 0
        self.events = []
        self.paths = {p.name for p in workspace.iterdir()} | set(allowed)

    def execute(self, name, arguments_json):
        if self.count >= self.limit:
            raise ResourceLimit("tool budget exhausted")
        self.count += 1
        try:
            args = json.loads(arguments_json)
        except ValueError:
            args = None
        path = args.get("path") if isinstance(args, dict) else None
        self.events.append(
            dict(
                tool=name if name in self.tool_names else "unknown",
                path=path if isinstance(path, str) and path in self.paths else None,
            )
        )
        if isinstance(args, dict):
            if name in ("write_file", "replace_text") and args.get("path") not in self.allowed:
                return '{"ok":false,"error":"outside task scope"}'
            if name == "run_command" and (
                self.live or args.get("command") not in [f"python -m compileall -q {p}" for p in self.allowed]
            ):
                return '{"ok":false,"error":"command unavailable in this trial"}'
        return super().execute(name, arguments_json)


def entire_history(history, user_index, contract, state, memories, schemas, budget, store, **kwargs):
    """Control for new pairs: same runtime, contract and state, all message groups, no compression."""
    prefix = [history[0]]
    if contract:
        prefix.append(dict(role="system", content=contract))
    if state:
        prefix.append(
            dict(
                role="system",
                content="Runtime state: " + json.dumps(state, ensure_ascii=False, separators=(",", ":")),
            )
        )
    if memories:
        raise ValueError("full-history control expects memory off")
    messages = prefix + history[1:]
    size = 8 + estimate(schemas) + sum(map(estimate, messages))
    manifest = dict(estimated_input=size, input_limit=budget.input_limit, memory_views=[])
    if size > budget.input_limit:
        manifest["reason"] = "full history exceeds the paired input envelope"
        raise ContextError("context_budget_exceeded", manifest)
    return messages, manifest


class Meter:
    def __init__(self, client):
        self.client = client
        self.requests = []

    def complete(self, messages, tools):
        size = 8 + estimate(tools) + sum(map(estimate, messages))
        self.requests.append(
            dict(
                estimate=size,
                feedback_visible=any("Task acceptance failed:" in (m.get("content") or "") for m in messages),
            )
        )
        return self.client.complete(messages, tools)


def basic_loop(task, client, router, steps):
    messages = [dict(role="system", content=system_prompt()), dict(role="user", content=task)]
    for _ in range(steps):
        if (
            8 + estimate(TOOL_SCHEMAS) + sum(map(estimate, messages))
            > PILOT["estimated_input_limit_per_post"]
        ):
            return "context_budget_exceeded"
        reply = client.complete(messages, TOOL_SCHEMAS)
        messages.append(reply.model_dump())
        if not reply.tool_calls:
            return "completed"
        for call in reply.tool_calls:
            result = router.execute(call.function.name, call.function.arguments)
            messages.append(dict(role="tool", tool_call_id=call.id, content=result))
    return "step_limit"


def seed_history(work, router):
    """Real producer session, no inference POST. Reopen SQLite for the scored consumer."""
    from trace_agent import TaskContract
    from trace_agent.llm import MockModelClient

    registry = work / "registry.py"
    target = registry.read_bytes()
    registry.write_text("# initial")
    producer = MockModelClient(
        [action("write_file", path="registry.py", content="# location=old.txt"), ModelMessage(content="done")]
    )
    check = (
        'import json,pathlib; print(json.dumps({"checks":{"installed":'
        'pathlib.Path("registry.py").read_text()=="# location=old.txt"}}))'
    )
    import sys

    contract = TaskContract(
        "code", ("registry.py",), check_argv=(sys.executable, "-c", check), required_checks=("installed",)
    )
    session = AgentSession(
        producer,
        ToolRouter(router.runtime),
        memory=MemoryService(work, trace=lambda _: None),
        trace=lambda _: None,
    )
    if session.send("install registry.py", contract=contract).report.acceptance["status"] != "accepted":
        raise RuntimeError("invalid producer fixture")
    registry.write_bytes(target)


def trial(root, task_id, arm, provider=None):
    spec = CATALOG["tasks"][task_id]
    limits = CATALOG["budgets"]
    work = root / "work"
    initial = materialize(spec, work)
    router = TrialRouter(work, spec["allowed"], limits["tools"], provider is not None)
    if spec.get("history"):
        seed_history(work, router)
    memory = (
        MemoryService(work, trace=lambda _: None)
        if arm in ("system_full", "memory_on", "memory_off")
        else None
    )
    if arm == "memory_off":
        retrieve = memory.retrieve_with_trace

        def suppress_injection(*args, **kwargs):
            candidates, trace = retrieve(*args, **kwargs)
            return [], {**trace, "withheld": [c.node.node_id for c in candidates]}

        memory.retrieve_with_trace = suppress_injection
    client = Meter(provider or Script(task_id))
    check_ms = []
    contract_run = TaskContract.run

    def timed_check(contract, workspace):
        started = time.monotonic()
        try:
            return contract_run(contract, workspace)
        finally:
            check_ms.append(round(1000 * (time.monotonic() - started), 2))

    report = None
    start = time.monotonic()
    try:
        if arm == "basic":
            status = basic_loop(spec["goal"], client, router, limits["model"])
        else:
            contract = None if arm == "gate" else contract_for(task_id)
            budget = ContextBudget(
                PILOT["estimated_input_limit_per_post"] + PILOT["output_limit_per_post"] + 256,
                PILOT["output_limit_per_post"],
                256,
            )
            session = AgentSession(
                client, router, limits["model"], memory=memory, context_budget=budget, trace=lambda _: None
            )
            control = (
                patch("trace_agent.session.build_context", entire_history)
                if arm == "full_history"
                else nullcontext()
            )
            with control, patch.object(TaskContract, "run", timed_check):
                report = session.send(
                    spec["goal"], contract=contract, checkpoint_id="trial" if arm == "system_full" else None
                ).report
            status = report.status
    except ResourceLimit:
        status = "tool_limit"
    execution_ms = round(1000 * (time.monotonic() - start), 2)
    accepted, detail = score(spec, work, initial, root / "score")
    attempts = report.acceptance.get("attempts", []) if report else []
    evidence_current = None
    if arm not in ("basic", "gate"):
        snapshot, error = RuntimeState.workspace_snapshot(work)
        evidence_current = bool(
            attempts
            and not error
            and report.acceptance["status"] == "accepted"
            and attempts[-1]["valid"]
            and attempts[-1]["fingerprint"] == fingerprint(snapshot)
        )
    (root / "requests.json").write_text(json.dumps(client.requests, indent=2))
    if report and not provider:
        (root / "report.json").write_text(report.to_json())
    return dict(
        status=status,
        scored=accepted,
        score_detail=detail,
        model_calls=len(client.requests),
        tool_calls=router.count,
        tools=router.events,
        evidence_current=evidence_current,
        withheld=(report.retrieval_trace.get("withheld", []) if report else []),
        false_completion=status == "completed" and not accepted,
        execution_ms=execution_ms,
        check_ms=check_ms,
        usage=[vars(u) if u else None for u in report.model_usage] if report else [],
        gate_ms=sum(e.duration_ms for e in report.tool_executions if e.name == "run_command")
        if report
        else 0,
        edits=sorted(
            {e.step for e in report.tool_executions if e.name in ("write_file", "replace_text") and e.ok}
        )
        if report
        else None,
        attempts=[v["passed"] for v in attempts],
        gate_commands=len(report.verification_commands) if report else 0,
        feedback_requests=sum(r["feedback_visible"] for r in client.requests),
        injected=[
            v["node_id"]
            for s in report.context_steps
            for v in s.get("memory_views", [])
            if v["visible_estimate"]
        ]
        if report
        else [],
        estimated_input=sum(r["estimate"] for r in client.requests),
        peak=max((r["estimate"] for r in client.requests), default=0),
        elapsed_ms=round(1000 * (time.monotonic() - start), 2),
        initial=initial,
    )
