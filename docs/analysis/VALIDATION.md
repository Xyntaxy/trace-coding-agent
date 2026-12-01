# 本轮运行记录

## P0 第二轮运行记录（2026-12-02）

分支：先在 `feat/p0-mock-provider` 提交 `bc169cc`，随后切到 `fix/p0-runtime-correctness`。全部为本地提交；没有推送或真实付费模型调用。上一轮待提交内容经检查，无真实 API Key 或第三方参考项目源码。

| 阶段 | 命令（工作目录 `D:/Desktop/TraceAgent`） | 实际结果 |
|---|---|---|
| 原基线复核 | `python -m pytest -q --basetemp .pytest-tmp\round2-baseline-confirm --tb=short` | 53 passed in 5.66s |
| 新增七项 Runtime 回归测试，修复前 | `python -m pytest -q tests/test_runtime_correctness.py --basetemp .pytest-tmp\before-gate --tb=line` | 6 failed、1 passed；旧实现错误报告 verified、丢失跨轮状态 |
| 门禁及会话修复后 | `python -m pytest -q tests/test_runtime_correctness.py tests/test_session.py tests/test_agent.py tests/test_mock_provider.py --basetemp .pytest-tmp\gate-final --tb=short` | 31 passed in 4.51s |
| 新增事件边界测试，修复前 | `python -m pytest -q tests/test_ui.py -k 'retention or parallel_event' --basetemp .pytest-tmp\before-events --tb=line` | 2 failed，4 deselected；第 501 条后 ID 重复 |
| 事件修复后 | `python -m pytest -q tests/test_ui.py --basetemp .pytest-tmp\events-final --tb=short` | 6 passed in 2.18s（当时 HTTP 旧游标测试尚未加入） |
| 全部修复和 HTTP 边界测试后 | `python -m pytest -q --basetemp .pytest-tmp\round2-all --tb=short` | 66 passed in 7.14s |
| Web 检查范围展示后再次复核 | `node --check src/trace_agent/web/app.js`；`python -m pytest -q --basetemp .pytest-tmp\round2-ui-final --tb=short` | JS 语法检查退出码 0；66 passed in 7.93s |

本轮新增测试 13 项（Runtime 10，Web 3），没有 SQLite 表结构迁移。文件快照逐工具扫描的性能、不同进程的隔离、事件重启后续号与任务级验收未被上述结果证明。修改文件与知识说明分别见 `src/trace_agent/runtime.py`、`session.py`、`ui.py`、`web/app.js`、`tests/test_runtime_correctness.py`、`tests/test_ui.py` 和 `docs/learning/` 下三份新文档。

日期：2026-12-02。所有模型路径为本地 Fake/Mock 或 httpx.MockTransport；未进行付费 API 推理。本轮未执行容器、远端部署、数据库迁移或推送。引用的第三方测试结果只限下列文件。

## 1. 主项目

原仓库位于 `D:/Desktop/智能体记忆构建与检索/02_多层次智能体记忆构建与可追溯检索/trace-coding-agent`，基线 c1aa1a5（35 commits）。当前工作目录 `D:/Desktop/TraceAgent` 原本为空 Git 仓库，执行本地 fetch 和 `git switch -c feat/p0-mock-provider FETCH_HEAD` 继承历史；原仓库分支保持 main。

环境：CPython 3.13.5（Windows/Anaconda）、pytest 8.3.4、openai 2.48.0、pydantic 2.10.3、httpx 0.28.1。只验证这一环境，不声称 Python 3.11/Linux 已跑过。依赖范围由 pyproject.toml 声明，当前尚无主项目锁文件。

| 位置/阶段 | 实际命令 | 结果 |
|---|---|---|
| 原仓库基线 | `python -m pytest -q` | 29 passed、19 errors in 7.60s；系统 pytest 临时目录 PermissionError |
| 原仓库修正临时目录 | `python -m pytest -q --basetemp .pytest-tmp\codex-baseline --tb=short` | 48 passed in 3.87s |
| 新目录初次 Mock | `python -m pytest -q --basetemp .pytest-tmp\codex-mock --tb=short` | 29 passed、21 errors，父目录 .pytest-tmp 不存在 |
| 创建父目录后 | 同上 | 50 passed in 3.47s |
| 初步回归 | `python -m pytest -q --basetemp .pytest-tmp\codex-final --tb=short` | 50 passed in 3.68s |
| 统一契约最终回归 | `python -m pytest -q --basetemp .pytest-tmp/provider-contract-01 --tb=short` | 53 passed in 6.05s |
| 离线演示 | `$env:PYTHONPATH='src'; python examples/mock_provider_demo.py` | completed，4 model calls、2 tool calls、answer.py，syntax verified |

首次复现：`python -m pip install -e ".[dev]"`；`New-Item -ItemType Directory -Path .pytest-tmp -Force`；再运行测试。pytest 会清理指定 basetemp，必须使用仓库下专用临时目录，不能指向用户文件。安装命令是复现步骤，本轮使用已有主环境，并未执行该全局安装。

## 2. 参考环境与获取

只读参考资料位于 `D:/Projects/traceagent-audit-20261202`，三个 zip 及解压目录在主仓库之外。获取路径形如 `https://codeload.github.com/<owner>/<repo>/zip/refs/heads/main`；ZIP comment 和 SHA-256 记录在 [REFERENCE_COMPARISON.md](REFERENCE_COMPARISON.md)。再次获取时应改用该文档固定 commit URL，避免 main 漂移；归档压缩字节可受服务端变化影响，commit 是源码身份依据。

独立环境创建和安装的实际命令：

```powershell
uv venv D:/Projects/traceagent-audit-20261202/.venv
uv pip install --python D:/Projects/traceagent-audit-20261202/.venv/Scripts/python.exe -r D:/Projects/traceagent-audit-20261202/arena/Multi-Agent-Algorithmic-Arena-main/backend/requirements.txt tiktoken
```

该环境用于选定参考测试，不写全局 Python。关键版本：pytest 8.3.4、pytest-asyncio 0.25.2、pydantic 2.14.4、tiktoken 0.14.0、aiosqlite 0.20.0、SQLAlchemy 2.0.36、FastAPI 0.115.6、httpx 0.28.1。不是 Tomato uv.lock 的完整复现，结论限选定测试。

## 3. Toolkit

在公开快照根目录用主环境运行 `python -m pytest -q --tb=short`，结果 `no tests ran in 0.03s`。源树仅见 MCP 打印式 test.py，没有 pytest 测试函数；未执行其 main、Web 服务或联网工具。未找到原本地 Toolkit 检出，因此此结果代表公开快照，不代表用户未找到的版本。

## 4. Tomato

首次在主环境运行选定 Context/Tracing 测试，collection 因缺 tiktoken/aiosqlite 失败；未把依赖缺失记为产品测试失败。独立环境、cwd 为 Tomato/backend，执行：

```powershell
& D:/Projects/traceagent-audit-20261202/.venv/Scripts/python.exe -m pytest -q tests/test_context.py tests/test_runtime_tracing.py tests/test_scripted_runtime.py --basetemp D:/Projects/traceagent-audit-20261202/tomato-selected-01 --tb=short
```

实际 **27 passed in 8.75s**。pytest-asyncio 提示 fixture loop scope 未显式配置。未跑整个 backend suite、桌面、真实 Provider 或沙箱验收。

## 5. Arena

cwd 为 Arena/backend，执行：

```powershell
$env:LLM_PROVIDER='mock'
& D:/Projects/traceagent-audit-20261202/.venv/Scripts/python.exe -m pytest -q tests/test_agents.py tests/test_openai_compatible_provider.py tests/test_benchmark_runner.py tests/test_benchmark_metrics.py --basetemp D:/Projects/traceagent-audit-20261202/arena-selected-01 --tb=short
```

实际 **92 passed、5 failed in 8.96s**。失败均在 test_benchmark_runner.py：

- test_source_snapshot_rejects_paths_outside_project_or_symlinks[app/link.py]：WinError 1314。
- test_freeze_case_snapshot_rejects_destination_symlink：WinError 1314。
- test_temporary_benchmark_database_isolated_and_creates_schema：SQLite unable to open database file。
- test_temporary_databases_do_not_collide_and_cleanup_on_exception：同上。
- test_temporary_database_cleanup_when_schema_creation_fails：同上。

未为得到绿色结果而跳过失败或改第三方测试。NamedTemporaryFile 同时被 SQLite 打开的跨平台原因是源码推断，未验证修复。未运行 PostgreSQL/Docker/真实推理，也没有复现实验成功率。

## 6. 交付检查与修改清单

最终 `git diff --check` 通过；README 及六份交付文档读取 UTF-8 正常，26 个本地 Markdown 链接均有目标。原仓库再次检查为 main、工作树干净，HEAD 为 c1aa1a5c3db775c31822146d1ce8f920accbe17c。本轮改动保留在新工作目录分支，未提交或推送。

| 文件 | 作用 |
|---|---|
| src/trace_agent/llm.py | 统一消息契约、OpenAI 转换、脚本 Mock、请求快照 |
| tests/test_mock_provider.py | 五个新离线回归测试 |
| examples/mock_provider_demo.py | 临时工作区、真实工具和记忆的可运行示例 |
| README.md | 离线入口和文档导航 |
| docs/analysis/CURRENT_AUDIT.md | 两项目模块对照和待修问题 |
| docs/analysis/REFERENCE_COMPARISON.md | 固定源码、许可检查和复用取舍 |
| docs/analysis/VALIDATION.md | 本次实际命令、结果、失败和范围 |
| docs/architecture/TRACEAGENT_DESIGN.md | 增量接口、状态、预算、恢复与评测设计 |
| docs/ROADMAP.md | 分阶段验收条件与依赖 |
| docs/learning/MOCK_PROVIDER.md | 本模块原理、调用链、示例和面试问答 |
