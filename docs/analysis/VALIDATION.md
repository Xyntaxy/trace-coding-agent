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

## Ubuntu 24.04 原生运行（2026-12-04）

在 `fix/p0-runtime-correctness` 的 `d7eb582` 上直接使用原检出。Ubuntu 24.04.3 以 `ntfs3` 读写挂载数据盘，已实际创建、读取并移除探针文件。Git 索引中的 68 个文件均为 `100644`、LF。初始工作树中 56 个文件为 CRLF，另 12 个为 LF，逐文件移除行尾 CR 后与索引字节完全一致。保留原 `core.filemode=false`，仅在本仓设置 `core.autocrlf=input`。复核时没有配置 Git remote 或上游分支。

在用户目录的 ext4 上用本机 Miniconda Python 创建独立 venv，执行 `python -m pip install -e '.[dev]'`。实测 Python 3.13.11、pytest 8.4.2、openai 2.54.0、SQLite 3.51.0，`pip check` 通过，内存数据库可创建 FTS5 虚表。未发现项目内 Windows venv。历史 `.pytest-tmp`、`.pytest_cache` 和 `__pycache__` 已由 Git 忽略。演示准备脚本使用 PowerShell，包含重建目标目录的操作，本次直接运行两个示例的检查文件。

| 检查 | 实际结果 |
|---|---|
| 完整 pytest，修复前，ext4 临时工作区 | 65 passed，1 failed，3.66 s。`search_code` 先返回 `tests/check.py`，已有测试要求首项为 `src/calculator.py` |
| 排序遍历目录及文件后，`tests/test_tools.py -k search_code` | 2 passed，8 deselected，0.42 s |
| 完整 pytest，修复后 | ext4 临时工作区 66 passed，3.73 s；NTFS 临时工作区 66 passed，2.88 s |
| `python examples/mock_provider_demo.py` | ext4 和 NTFS 上均为 `completed`，4 次 Mock 模型调用、2 次工具调用，写入 `answer.py` 并通过 Python 语法编译 |
| `examples/order_demo` 初始样例 | 2 failed，1 passed。订单总额实际 165、期望 135，折后价实际 120、期望 80 |
| `examples/demo_project` 初始样例 | 1 failed。`divide(6, 2)` 实际 12、期望 3。两个样例均保留演示用的故障起点 |
| 安装入口和 Web 资源 | `trace-agent --help` 和 `trace-agent-ui --help` 均退出 0。使用本机 VS Code 内置的 Node v24.22.1 执行 `--check src/trace_agent/web/app.js`，退出 0 |

在仓库根目录激活 Linux venv 后，可用以下 Bash 命令复测。每次新建结果目录可避免 pytest 清理历史 `--basetemp`。如需验证 NTFS，在第一行改用 `results=$(mktemp -d "$PWD/workspace/linux-validation-XXXXXX")`。

```bash
results=$(mktemp -d)
export PYTHONDONTWRITEBYTECODE=1
python -m pytest -q --basetemp "$results/tests" -o cache_dir="$results/cache"
TMPDIR="$results" python examples/mock_provider_demo.py
```

本次进程未配置 `OPENAI_API_KEY` 和 `OPENAI_MODEL`，真实模型端到端及多轮交互验收未运行。

## P0.1 · Magpie 真实模型验收（2026-12-04）

Ubuntu 独立环境基线 66 passed（3.79 s）。本机 Magpie 通过 Chat Completions 完成两个独立的真实代码修复：计算器 1 failed → 1 passed，订单 2 failed / 1 passed → 3 passed，验收测试字节一致。真实门禁探针拦截提前完成；一步预算探针停在 `step_limit / unverified`。20 次推理 POST 含 1 次 401；19 个成功响应报告共 30,182 tokens。工程修复为按模型步骤保留可选 usage，新增回归先 2 failed、后 2 passed，最终完整套件 68 passed（3.89 s）。真实模型的二次修复能力尚无本轮样本。详见[线路、用量与任务证据](P01_MAGPIE_ACCEPTANCE.md)及[后续模块与验收标准](P01_NEXT_STEPS.md)。

## P0.2 · 任务级验收与门禁复核（2026-12-04）

基线 68 passed（3.29 s）。旧门禁在 pytest 版本查询、仅收集和全跳过三种实际运行中均给出了 `completed / verified`。本轮增加调用方任务契约、独立的命名断言检查、当前版本证据与失败反馈。28 项新增离线回归通过（5.52 s）；完整测试在 ext4 为 96 passed（9.00 s），在 NTFS 为 96 passed（7.91 s）。原 Mock 示例和 Web JS 语法检查通过。真实推理请求为 0。实现范围、既有限制和下一轮实验预算详见 [P0.2 审查与实施报告](P02_TASK_ACCEPTANCE.md)。

## P0.2 收尾与 P0.3 开发准备（2026-12-04）

原 21 个候选文件基线 96 passed（8.76 s）；最终完整复测 96 passed（8.77 s）。本机 Magpie 的 `volcengine/doubao-seed-2.1-lite` 完成订单、计算器和整数分摊三项任务，使用 14/18 次推理 POST、31,421 tokens，三项均在首次独立契约验收时通过；在全新 pristine 副本上的外部复测分别为 7、6、6 项通过。真实失败反馈与预算耗尽未发生，五项相关离线控制另测通过。仓库外探针复现大小写项目标识碰撞、过时记忆标签、BM25 次序反转及取消后工具结果缺口。未修改运行时代码。详见[逐任务与提交范围](P02_REAL_MODEL_ACCEPTANCE.md)、[Context / Memory 源码审查](P03_CONTEXT_MEMORY_AUDIT.md)及[P0.3 增量计划](P03_IMPLEMENTATION_PLAN.md)。
