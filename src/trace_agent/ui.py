from __future__ import annotations

import argparse
import json
import mimetypes
import re
from pathlib import Path
from contextlib import contextmanager
import threading
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import studio
from .acceptance import TaskContract
from .bootstrap import create_session
from .checkpoint import CheckpointError, Journal, Paused
from .session import AgentSession


class AgentWebApp:
    """JSON-facing adapter shared by the HTTP handler and tests."""

    def __init__(self, session: AgentSession) -> None:
        self.session = session
        self.event_lock = threading.Lock()
        self.events: list[dict[str, Any]] = []
        self._next_event_id = 1
        self.handle = session.session_id
        self.step = None
        self.event_turn = None
        self.revision = 0
        self.project_lock = threading.Lock()
        self.running = False
        self._upstream_trace = session.trace
        session.trace = self.record_event
        if session.memory is not None:
            session.memory.trace_output = self.record_event

    def record_event(self, message: str) -> None:
        kind = "runtime"
        labels = {
            "[USER]": "user",
            "[STEP": "step",
            "[TOOL CALL]": "tool_call",
            "[TOOL RESULT]": "tool_result",
            "[MEMORY RETRIEVED]": "memory",
            "[VERIFICATION REQUIRED]": "verification",
            "[FINAL]": "final",
            "[MODEL ERROR]": "error",
            "[CANCELLED]": "cancelled",
        }
        for prefix, label in labels.items():
            if message.lstrip().startswith(prefix):
                kind = label
                break
        if message.startswith("[ACCEPTANCE") or message.startswith("Task acceptance failed:"):
            kind = "acceptance"
        with self.event_lock:
            match = re.match(r"\[STEP (\d+)\]", message.strip())
            if self.event_turn != self.session.turn_count:
                self.step = None
                self.event_turn = self.session.turn_count
            if match:
                self.step = int(match[1])
            if kind == "user":
                self.step = None
            self.events.append(
                {
                    "id": self._next_event_id,
                    "kind": kind,
                    "message": self.public(message.strip()),
                    "turn": self.session.turn_count,
                    "step": self.step,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }
            )
            self._next_event_id += 1
            if len(self.events) > 500:
                self.events = self.events[-500:]
        self._upstream_trace(self.public(message))

    @property
    def key(self):
        return getattr(getattr(getattr(self.session, "client", None), "client", None), "api_key", None)

    def public(self, value):
        return studio.public(value, self.key)

    def state(self, compact=False) -> dict[str, Any]:
        memory = self.session.memory
        report = self.session.last_report
        return {
            "version": 2,
            "handle": self.handle,
            "revision": self.revision,
            "session": {
                "id": self.session.session_id,
                "turns": self.session.turn_count,
                "messages": len(self.session.history()),
                "workspace": str(self.session.router.runtime.workspace),
                "max_steps": self.session.max_steps,
                "closed": self.session.closed,
                "running": self.running,
                "checkpoint_id": getattr(self.session, "checkpoint_id", None),
            },
            "tools": list(self.session.router.tool_names),
            "memory": {
                "mode": getattr(memory, "mode", "off") if memory else "off",
                "project": getattr(memory, "project_id", None) if memory else None,
                "database": str(getattr(getattr(memory, "store", None), "path", "")) if memory else None,
            },
            "conversation": [
                {"role": message["role"], "content": message["content"]}
                for message in self.session.history()
                if message.get("role") in {"user", "assistant"} and message.get("content")
            ],
            "report": report.to_dict() if report and not compact else None,
            "reports": [
                dict(turn=item.turn, task=item.task, status=item.status) if compact else item.to_dict()
                for item in self.session.reports()
            ],
        }

    @contextmanager
    def execution(self):
        if not self.project_lock.acquire(blocking=False):
            raise CheckpointError("workspace already running a task")
        self.running = True
        try:
            yield
        except Paused:
            pass
        finally:
            self.revision += 1
            self.running = False
            self.project_lock.release()

    def send(self, task: str, checkpoint_id=None, contract=None, compact=False):
        if not isinstance(task, str) or not task.strip():
            raise ValueError("task must not be empty")
        options = {}
        if checkpoint_id is not None:
            options["checkpoint_id"] = checkpoint_id
        if contract is not None:
            options["contract"] = contract
        with self.execution():
            self.session.send(task.strip(), **options)
        return self.state(compact)

    def resume(self, checkpoint_id, compact=False):
        with self.execution():
            self.session.resume(checkpoint_id)
        return self.state(compact)

    def report(self, turn):
        for item in self.session.reports():
            if item.turn == turn:
                return item.to_dict()
        raise ValueError("unknown report")

    def cancel(self) -> dict[str, Any]:
        requested = self.session.request_cancel() if self.running else False
        if requested:
            self.record_event("[CANCEL REQUESTED]\nWaiting for the current operation to return.")
        return {"requested": requested, "running": self.running}

    def events_after(self, event_id: int) -> dict[str, Any]:
        with self.event_lock:
            oldest = self.events[0]["id"] if self.events else self._next_event_id
            latest = self._next_event_id - 1
            cursor_ahead = event_id > latest
            gap = event_id < oldest - 1
            events = [event for event in self.events if event["id"] > event_id or cursor_ahead]
        return {
            "events": events,
            "handle": self.handle,
            "revision": self.revision,
            "running": self.running,
            "gap": gap,
            "cursor_ahead": cursor_ahead,
            "oldest_available": oldest,
            "latest_id": latest,
        }

    def diff(self) -> dict[str, Any]:
        payload = json.loads(
            self.session.router.execute("run_command", json.dumps({"command": "git diff --no-ext-diff -- ."}))
        )
        if not payload.get("ok"):
            raise RuntimeError(payload.get("error", "git diff failed"))
        result = payload["result"]
        if result.get("exit_code") != 0:
            raise RuntimeError(result.get("stderr") or "git diff failed")
        return {"diff": result.get("stdout", ""), "truncated": result.get("truncated", False)}


class Studio:
    def __init__(self, app, factory=None, workspaces=(), evaluation_dir=None):
        self.default = app.handle
        self.apps = {app.handle: app}
        root = Path(app.session.router.runtime.workspace).resolve()
        self.roots = list(dict.fromkeys([root, *(Path(w).resolve() for w in workspaces)]))
        self.locks = {w: threading.Lock() for w in self.roots}
        app.project_lock = self.locks[root]
        self.factory = factory
        self.lock = threading.Lock()
        self.evaluation = studio.EvaluationRun(evaluation_dir)

    def catalog(self):
        with self.lock:
            return dict(
                default=self.default,
                can_create=bool(self.factory),
                workspaces=list(map(str, self.roots)),
                sessions=[
                    dict(
                        handle=a.handle,
                        id=a.session.session_id,
                        workspace=str(a.session.router.runtime.workspace),
                        running=a.running,
                    )
                    for a in self.apps.values()
                ],
            )

    def create(self, workspace):
        if not self.factory or workspace not in [str(p) for p in self.roots]:
            raise ValueError("workspace is not configured")
        with self.lock:
            if len(self.apps) >= 64:
                raise ValueError("process session limit reached")
            app = AgentWebApp(self.factory(Path(workspace)))
            app.project_lock = self.locks[Path(workspace)]
            self.apps[app.handle] = app
        return dict(handle=app.handle)


def make_handler(app, *, factory=None, workspaces=(), evaluation_dir=None):
    hub = Studio(app, factory, workspaces, evaluation_dir)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self._dispatch(False)

        def do_POST(self):
            self._dispatch(True)

        def _dispatch(self, post):
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)

            def param(key, default=""):
                return query.get(key, [default])[0]

            path = parsed.path
            try:
                host = self.headers.get("Host", "").lower()
                port = self.server.server_port
                local = {
                    f"{name}:{port}"
                    for name in ("localhost", "127.0.0.1", "[::1]", self.server.server_address[0])
                }
                if port == 80:
                    local |= {"localhost", "127.0.0.1", "[::1]"}
                if host not in local or self.headers.get("Origin", "http://" + host) != "http://" + host:
                    self._json(403, {"error": "untrusted origin"})
                    return
                if not post and path in {
                    "/",
                    "/index.html",
                    "/app.js",
                    "/studio.js",
                    "/studio.css",
                    "/style.css",
                    "/activity.css",
                    "/theme.css",
                }:
                    self._asset("index.html" if path == "/" else path[1:])
                    return
                app = hub.apps.get(param("session", hub.default))
                if not app:
                    self._json(404, {"error": "unknown Studio session"})
                    return
                compact = param("view") == "studio"
                if not post:
                    if path == "/api/sessions":
                        result = hub.catalog()
                    elif path == "/api/state":
                        result = app.state(compact)
                    elif path == "/api/events":
                        result = app.events_after(int(param("after", "0")))
                    elif path == "/api/report":
                        result = app.report(int(param("turn")))
                    elif path == "/api/verification":
                        result = studio.proof_view(app.session, app.report(int(param("turn"))))
                    elif path == "/api/checkpoint":
                        result = Journal(app.session.router.runtime.workspace, param("id")).inspect()
                    elif path == "/api/checkpoints":
                        result = studio.checkpoint_list(app.session.router.runtime.workspace)
                    elif path == "/api/diff":
                        result = app.diff()
                    elif path == "/api/memory":
                        result = studio.memory_page(
                            app.session.memory, param("layer", "L0"), int(param("offset", "0")), app.key
                        )
                    elif path == "/api/observation":
                        result = studio.observation_page(
                            app.session, param("ref"), int(param("offset", "0")), app.key
                        )
                    elif (
                        path == "/api/evaluation"
                        and Path(app.session.router.runtime.workspace).resolve() == hub.roots[0]
                    ):
                        result = hub.evaluation.view(int(param("row")) if "row" in query else None)
                    else:
                        self._json(404, {"error": "not found"})
                        return
                else:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 <= length <= 65536 or (
                        self.headers.get_content_type() != "application/json"
                        and (length or path not in {"/api/cancel", "/api/pause"})
                    ):
                        self._json(400, {"error": "expected bounded JSON request"})
                        return
                    data = json.loads(self.rfile.read(length) or b"{}")
                    if not isinstance(data, dict):
                        raise ValueError("expected JSON object")
                    if path == "/api/sessions":
                        result = hub.create(data.get("workspace"))
                    elif path == "/api/cancel":
                        result = app.cancel()
                    elif path == "/api/pause":
                        result = {"requested": app.session.request_pause()}
                    elif path == "/api/resume":
                        result = app.resume(data.get("checkpoint_id"), compact)
                    elif path == "/api/send":
                        contract = data.get("contract")
                        if contract is not None:
                            if (
                                not isinstance(contract, dict)
                                or set(contract) - {"kind", "allowed_files", "pytest_nodes"}
                                or contract.get("kind") not in {"code", "read_only"}
                            ):
                                raise ValueError("Studio accepts read-only or named pytest contracts")
                            contract = TaskContract(**contract)
                        result = app.send(data.get("task", ""), data.get("checkpoint_id"), contract, compact)
                    else:
                        self._json(404, {"error": "not found"})
                        return
                self._json(200, app.public(result))
            except CheckpointError as exc:
                self._json(409, {"error": app.public(str(exc))})
            except (ValueError, TypeError, KeyError) as exc:
                self._json(400, {"error": app.public(str(exc))})
            except (BrokenPipeError, ConnectionResetError):
                return
            except Exception as exc:
                self._json(500, {"error": type(exc).__name__})

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
            )
            super().end_headers()

        def _asset(self, name: str) -> None:
            data = files("trace_agent.web").joinpath(name).read_bytes()
            content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:
            return

    return Handler


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the Trace Coding Agent web UI")
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--max-steps", type=int, default=20)
    parser.add_argument("--memory", choices=("off", "trace", "full"), default="full")
    parser.add_argument("--memory-db")
    add_studio_options(parser)
    return parser


def add_studio_options(parser):
    parser.add_argument(
        "--studio-workspace", action="append", default=[], help="Additional operator-approved workspace"
    )
    parser.add_argument("--evaluation-dir", help="Read one Evaluation Harness output directory")


def serve_configured(session, args):
    def factory(path):
        return create_session(path, args.max_steps, args.memory, args.memory_db, checkpointed=True)

    return serve(
        session,
        args.host,
        args.port,
        factory=factory,
        workspaces=args.studio_workspace,
        evaluation_dir=args.evaluation_dir,
    )


def serve(session: AgentSession, host: str = "127.0.0.1", port: int = 8765, **studio_options) -> int:
    server = ThreadingHTTPServer((host, port), make_handler(AgentWebApp(session), **studio_options))
    print(f"Trace Coding Agent UI: http://{host}:{port}")
    print("Open this address in your browser. Press Ctrl+C to stop the server.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        session.close()
        server.server_close()
    return 0


def main() -> None:
    args = build_parser().parse_args()
    session = create_session(args.workspace, args.max_steps, args.memory, args.memory_db, checkpointed=True)
    raise SystemExit(serve_configured(session, args))


if __name__ == "__main__":
    main()
