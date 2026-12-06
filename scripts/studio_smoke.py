"""Exercise the real Studio in Chromium with a deterministic DocGuard repair (optional Playwright)."""

import argparse
import ast
import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from trace_agent.llm import MockModelClient, ModelFunction, ModelMessage, ModelToolCall
from trace_agent.memory import MemoryService
from trace_agent.session import AgentSession
from trace_agent.tools import ToolRouter, ToolRuntime
from trace_agent.ui import AgentWebApp, make_handler

FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "doc_guard_demo"
TASK = "修复 DocGuard 对嵌套文档相对路径和文件内片段的处理。"


def edit(path, old, new):
    args = json.dumps(dict(path="docguard/" + path, old_text=old, new_text=new))
    return ModelMessage(tool_calls=(ModelToolCall(path, ModelFunction("replace_text", args)),))


def browser_demo(output, evaluation, chrome):
    from playwright.sync_api import sync_playwright

    output.mkdir(parents=True, exist_ok=False)
    os.environ.update(
        TRACE_CHECKPOINT_DIR=str(output / "checkpoints"), TRACE_OBSERVATION_DIR=str(output / "observations")
    )
    work = output / "docguard"
    shutil.copytree(
        FIXTURE,
        work,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".pytest-tmp", ".trace-agent"),
    )
    checks = sorted(work.glob("*_check.py"))
    nodes = [
        f"{file.name}::{n.name}"
        for file in checks
        for n in ast.parse(file.read_text()).body
        if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")
    ]

    def grade():
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-o", "addopts=", "-q", *[p.name for p in checks]],
            cwd=work,
            capture_output=True,
            text=True,
            timeout=60,
        )

    before = grade()
    assert before.returncode == 1, before.stdout
    sessions = []

    def factory(root):
        responses = (
            [
                edit(
                    "parser.py",
                    "return destination, None",
                    'path, _, fragment = destination.partition("#")\n    return path, fragment or None',
                ),
                ModelMessage(content="已修改片段解析，请执行约定的行为检查。"),
                edit(
                    "resolver.py",
                    "return (root / link.path).resolve()",
                    "return (link.source.parent / link.path).resolve()",
                ),
                ModelMessage(content="已更新解析器和相对路径定位，请复核 DocGuard 契约。"),
            ]
            if not sessions
            else [ModelMessage(content="已复查 DocGuard 的解析器记录。")]
        )
        session = AgentSession(
            MockModelClient(responses),
            ToolRouter(ToolRuntime(root)),
            memory=MemoryService(root),
            trace=lambda _: None,
        )
        sessions.append(session)
        return session

    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), make_handler(AgentWebApp(factory(work)), factory=factory, evaluation_dir=evaluation)
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    errors = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=chrome)
            page = browser.new_page(viewport={"width": 1536, "height": 960})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{server.server_port}")
            page.wait_for_selector("#session .fact")
            initial = page.locator("#session-choice").input_value()
            page.click("#options summary")
            page.select_option("#contract-kind", "code")
            page.fill("#allowed", "docguard/parser.py\ndocguard/resolver.py")
            page.fill("#nodes", "\n".join(nodes))
            page.fill("#checkpoint-id", "docguard")
            page.click("#options summary")
            page.fill("#task", TASK)
            page.click("#send")
            page.wait_for_selector("#report .status-completed")
            report = sessions[0].last_report.to_dict()
            assert [a["passed"] for a in report["acceptance"]["attempts"]] == [False, True]
            assert "Task acceptance failed" in str(sessions[0].client.calls[2][0])
            assert sorted(report["changed_files"]) == ["docguard/parser.py", "docguard/resolver.py"]
            assert page.locator("#file-diffs details").count() == 2
            page.click("[data-panel=context]")
            page.wait_for_selector("#inspector article")
            assert page.locator("#inspector article").count() == len(report["context_steps"])
            assert "未提供" in page.locator("#inspector").inner_text()
            page.screenshot(path=output / "context.png")
            page.click("[data-panel=verification]")
            page.wait_for_selector("#proof-refresh")
            assert "accepted" in page.locator("#inspector").inner_text()
            page.screenshot(path=output / "verification.png")
            after = grade()
            assert after.returncode == 0, after.stdout
            page.click("[data-panel=checkpoints]")
            page.wait_for_selector("#inspector article")
            assert "succeeded" in page.locator("#inspector").inner_text()
            page.click("#new-session")
            page.wait_for_function('(id)=>document.querySelector("#session-choice").value!==id', arg=initial)
            page.click("#options summary")
            page.select_option("#contract-kind", "read_only")
            page.click("#options summary")
            page.fill("#task", "复查 docguard/parser.py 和 docguard/resolver.py 的代码修改和来源")
            page.click("#send")
            page.wait_for_function('()=>document.querySelector("#report .status-completed")!==null')
            follow = sessions[1].last_report.to_dict()
            assert follow["context_steps"][0]["injected"]
            page.click("[data-panel=memory]")
            page.wait_for_selector("#inspector [data-ref]")
            page.locator("#inspector [data-ref]").first.click()
            page.wait_for_selector("#inspector .row > div > pre")
            page.screenshot(path=output / "memory.png")
            second = page.locator("#session-choice").input_value()
            page.reload()
            page.wait_for_selector("#report .status-completed")
            assert page.locator("#session-choice").input_value() == second
            page.context.set_offline(True)
            page.wait_for_selector("#health[data-error=true]")
            page.context.set_offline(False)
            page.wait_for_selector("#health[data-error=false]")
            page.select_option("#session-choice", initial)
            page.click("[data-panel=verification]")
            page.wait_for_selector("#proof-refresh")
            with (work / "docguard/parser.py").open("a") as f:
                f.write("\n# External workspace change after independent grading\n")
            page.get_by_text("invalidated", exact=True).wait_for()
            page.click("#new-session")
            page.wait_for_function('(id)=>document.querySelector("#session-choice").value!==id', arg=initial)
            page.fill("#task", "复查 docguard/parser.py 的来源")
            page.click("#send")
            page.wait_for_selector("#report .status-completed", state="attached")
            changed = sessions[-1].last_report.to_dict()
            stale = [
                c["node_id"] for c in changed["retrieval_trace"]["candidates"] if c["decision"] == "stale"
            ]
            assert stale and not set(stale).intersection(
                v["node_id"] for v in changed["context_steps"][0]["memory_views"] if v["visible_estimate"]
            )
            page.click("[data-panel=memory]")
            page.get_by_text("本轮检索排名、信号与筛选原因", exact=True).click()
            assert "stale" in page.locator("#inspector").inner_text()
            page.click("[data-panel=evaluation]")
            page.get_by_role("heading", name="Evaluation Dashboard").wait_for()
            count = 0
            if evaluation:
                page.wait_for_selector("#suite")
                page.select_option("#suite", "verification")
                page.wait_for_selector("[data-row]")
                page.locator("[data-row]").first.click()
                page.wait_for_selector("#inspector details[open]")
                page.screenshot(path=output / "evaluation.png")
                rows = list(map(json.loads, (evaluation / "results.jsonl").read_text().splitlines()))
                served = page.evaluate("async () => (await (await fetch('/api/evaluation')).json()).rows")
                assert [(r["suite"], r["strategy"], r["task"]) for r in served] == [
                    (r["suite"], r["strategy"], r["task"]) for r in rows
                ]
                count = len(served)
            assert not errors, errors
            result = dict(
                before=before.stdout.strip().splitlines()[-1],
                after=after.stdout.strip().splitlines()[-1],
                contract_nodes=len(nodes),
                attempts=[
                    {k: a[k] for k in ("passed", "step", "exit_code")}
                    for a in report["acceptance"]["attempts"]
                ],
                context_steps=len(report["context_steps"]),
                injected=follow["context_steps"][0]["injected"],
                checkpoint="succeeded",
                post_edit="invalidated",
                stale_candidates=len(stale),
                evaluation_rows=count,
                page_errors=errors,
                evaluations_read_only=True,
                model="MockModelClient",
                reload=True,
                reconnect=True,
            )
            (output / "browser.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
            print(json.dumps(result, ensure_ascii=False))
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        for session in sessions:
            session.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--evaluation-dir", type=Path)
    parser.add_argument("--chrome")
    args = parser.parse_args()
    browser_demo(args.output.resolve(), args.evaluation_dir, args.chrome)
