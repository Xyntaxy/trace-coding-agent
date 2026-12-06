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

## P0.3 上下文工程（2026-12-04）

起点为 `fix/p0-runtime-correctness` 的 `50724c8`，跟踪 `origin/fix/p0-runtime-correctness`。开始时工作区和暂存区干净。在原 NTFS 工程目录和已有 Ubuntu Python 3.13.11 虚拟环境运行，测试子进程继承同一环境的 `PATH`。

| 验证项 | 实际结果 |
|---|---|
| 修改前完整 pytest，ext4 临时目录 | 96 passed in 8.93s |
| 修改后完整 pytest，ext4 临时目录 | 114 passed in 8.98s |
| 修改后完整 pytest，NTFS 临时目录 | 114 passed in 8.28s |
| 原有 Mock 演示 | completed，4 次 Mock 响应、2 次工具执行，Python 语法验证通过 |
| P0.3 真实推理 | 0 次 POST；本节全部效果数据来自离线运行 |

新增 18 项确定性用例，覆盖多轮历史、超大单次输出、重复/变化版本、可分页索引、跨工具组取消、孤立结果、必要信息超限、失败诊断与原始参数、真实 pytest 契约失败再修复、失效证据、记忆录取、中文/代码预算与两种窗口、用量缺失/对账、输出上限透传与截断停止、存储异常及 L0 收尾。原 96 项均保留。Adapter 通过 SDK 离线传输及捕获请求测试。真实网关能否以该参数正常限制输出尚待实测。[回归用例](../../tests/test_context.py)

### 固定脚本的前后对照

在仓库根目录激活项目的 Linux Python 环境，然后执行 `PYTHONPATH=src python scripts/context_replay.py --compare`。脚本从现有 Git 对象读取已提交的 Python 包，用临时 zip 导入旧实现，两个实现分别创建临时工作区。比较前锁定任务、源码、契约、结果上限及响应脚本。包含新版 schema 的实际请求参与计量。每个实现共 53 次 Mock 请求；同任务每个工具的原始结果序列经规范 JSON 哈希比对一致。下面的峰值和累计量按相同的 UTF-8 保守估算器从 Mock 捕获的请求计算。重复字节表示同一请求内与已出现 tool 正文完全相同的字节，重复引用也计入。压缩率按两个实现跨请求累计发送的 tool 正文字节计算。

| 场景 | 请求数 | 峰值，原 → 新 | 累计估算输入，原 → 新 | 工具字节，原 → 新（降幅） | 其中重复字节，原 → 新 |
|---|---:|---:|---:|---:|---:|
| 只读任务，交替反复读文件和搜索 | 13 | 85,764 → 19,197 | 574,710 → 205,260 | 503,854 → 142,934（71.6%） | 369,145 → 5,561 |
| 写入、契约失败、重复检查、再次修改 | 16 | 87,081 → 20,791 | 677,292 → 245,996 | 586,730 → 161,320（72.5%） | 435,128 → 6,759 |
| 同一 Session 的 12 个用户轮次，各检查不同编译日志 | 24 | 157,065 → 30,463 | 1,903,156 → 664,421 | 1,660,268 → 530,189（68.1%） | 0 → 0 |

三个场景的每条请求均保留当前用户目标和指定契约，所有 tool ID 在其声明组内成对闭合。前两项终态均为 `completed / accepted`；修复任务的固定检查结果在两组均为 `[false, true]`，独立读取最终文件为 `2`。第三项两组均有 12 次只读验收通过，文件内容复核与初始快照一致。最后一个场景没有重复 tool 正文，输入下降来自历史选择及摘要。默认窗口 32,768，最大输出 2,048，固定余量 256，输入上限 30,464。

修复任务最后一个请求中，工具输出占 15,240，声明调用与参数占 2,119，schema 占 2,039，系统 631，契约 263，运行状态 277，任务 77，反馈 90，普通历史 47，封装 8，共 20,791。该组记忆关闭，记忆预算控制由独立回归验证。Mock 的固定决策不能回答模型会否在压缩后自主找到同一修复，以上数据亦无法推算供应商实际费用。本机本轮逐项统计保存在 `/tmp/traceagent-p03-replay-fUVVYY/final.json`，可用上述命令重新生成。

### 修改范围

新增 `src/trace_agent/context.py`、`src/trace_agent/observations.py`、`scripts/context_replay.py` 和 `tests/test_context.py`。调整 `src/trace_agent/` 下的 `config.py`、`bootstrap.py`、`llm.py`、`session.py`、`runtime.py`、`tools.py`、`cli.py` 与 `memory/service.py`。文档涉及 `README.md`、本记录、[上下文与记忆审查](P03_CONTEXT_MEMORY_AUDIT.md)、[P0.4 实施与实验计划](P03_IMPLEMENTATION_PLAN.md)。合计 16 个候选文件，4 个新增、12 个已跟踪修改。无依赖升级、数据库迁移或样例起点修改。

## P0.3 本地检查点与三策略对照

GitHub 的 PR #1 合并状态接口返回 HTTP 204。工作起点 `feat/p03-context-engineering`、本地 `main` 与远程 `main` 均为 `b4a80c1`，该提交第二父提交 `11967ea` 与远程 PR head 相同。继承了前节的 16 个未提交文件和合并后的 README。P0.1 的两个真实修复已外部复测，P0.2 的三个真实任务均已由固定契约及独立评分验收。两轮均未观察到真实模型从首次契约失败恢复。此次真实推理 POST 为 0。

继承工作区的完整测试基线为 **114 passed in 9.43s**。本轮新增 3 项回归，涉及带 SQLite 证据的超长记忆、单行中部编译诊断和网关错误的凭据回显。后两项在修复前均失败，修复后均通过。最终完整测试在 ext4 临时工作区 **117 passed in 8.95s**，在 NTFS 临时工作区 **117 passed in 8.20s**。既有 Mock 演示仍为 4 次模型响应、2 次工具执行，语法验证通过。

在已激活的项目 Ubuntu 环境中，从仓库根目录执行 `PYTHONPATH=src python scripts/context_replay.py --compare`。原版和固定窗口臂从同一提交 `50724c8` 导入代码。固定窗口臂在 Mock 接收请求前保留首条系统指令和最后八组消息，每批工具声明/结果计作一组，无额外语义规则。当前策略走正式 `AgentSession`。三个臂使用相同夹具、脚本、工作区起点和评分。脚本逐项核对请求数、原始工具结果序列哈希、契约尝试、终态和独立评分。新加入的两轮版本任务在两轮间从外部更新同一个 `parser.py`，评分检查各轮实际看到的版本。基线实现与原三个任务仍沿用前节设置。

| 策略（各 57 次请求） | 峰值估算输入 | 累计估算输入 | 累计重复工具正文字节 | 关键事实命中 / 应出现 | 超出 30,464 的请求 |
|---|---:|---:|---:|---:|---:|
| 原版全历史 | 157,065 | 3,213,692 | 804,273 | 142/142（100%） | 38 |
| 最近八组 | 60,334 | 1,746,926 | 641,395 | 106/142（74.6%） | 19 |
| P0.3 | 30,463 | 1,175,701 | 12,320 | 142/142（100%） | 0 |

分母为每次请求的用户目标及固定契约，加上在相应步骤应见的失败检查、日志诊断位置或当前源码版本。评分按消息角色和内容匹配。四个任务的事实分母依次是 26、46、60、10。固定窗口分别命中 15、21、60、10 项。原版和 P0.3 均全部命中。源码换版任务中，P0.3 的累计输入 60,024，原版与固定窗口均为 58,534，说明在短且不重复的任务上，状态与 schema 也会增加输入开销。三组所有请求的工具协议均闭合，所有场景结束时均为 `completed / accepted`，外部结果符合夹具预期。固定窗口丢失事实后仍能完成同一脚本，恰说明 Mock 终态无法证明模型推理能力。这里的 Token 数是统一估算，费用和实际模型效果待另行授权评测。

结构化结果及两次最终测试日志在 `~/.local/state/traceagent/p03-checkpoint-v5ChUNYi/`。内存预算冲突、必要条件超限、分页失败与中断工具组的专项验收由 `tests/test_context.py` 独立覆盖。文件范围仍为前节所列 16 个文件，本次在原实现上增补了记忆选择接口、错误摘录、Provider 错误处理、回放与对应测试。未迁移 SQLite 格式。[实现与边界](P03_CONTEXT_MEMORY_AUDIT.md)、[P0.4 路线与实模预算](P03_IMPLEMENTATION_PLAN.md)

## P0.4 分层记忆与跨会话评测 · 2026-12-05

从 `9036bb9` 的 117 passed 出发。新增 11 项确定性回归，Ubuntu 本机虚拟环境完整复测 ext4 **128 passed in 10.20s**、NTFS **128 passed in 8.72s**。P0.3 上下文回放仍保留 142/142 项关键事实，57 次当前策略请求均在输入预算内。

固定检索集上，P0.3 → P0.4 的 Recall@2 为 0.333 → 1.000，MRR 为 0.167 → 1.000，陈旧及外项目实际注入分别由 2/10 降至 0/10。另用两个全新 Session 做登记文件修复对照：登记变更后原策略和仅改排序均产生旧值，契约拒绝；完整策略回读当前登记文件，独立评分通过。固定响应脚本只验证上述工程行为。真实推理请求 0。逐臂数据、存储策略、边界、复现命令和 P0.5 恢复验收条件见 [P0.4 实施报告](P04_MEMORY_ENGINEERING.md)。

## P0.5 任务持久化与进程级恢复 · 2026-12-05

P0.4 `d115a7e` 基线 **128 passed in 11.02s**。在独立 P0.5 分支新增 22 项参数化用例，完整复测 ext4 **150 passed in 26.20s**、NTFS **150 passed in 22.91s**。真实子进程退出后的恢复重建了同一轮固定契约、待验证集合、消息协议与预算。未知命令效果及正在执行的验收进入人工核查。单写者竞争、事务中退出、索引或原文缺失、身份及完整性错误均有独立回归。

同一账本任务的不中断 / 从头重做 / Checkpoint 恢复三臂累计模型调用为 2 / 3 / 2，工具调用为 1 / 2 / 1，最终条数为 1 / 2 / 1。独立契约只接受准确一条，恢复臂在剩余一个模型槽内完成。从本地工作进程执行 resume 到报告返回的单次测量为 63.82 ms。P0.3、P0.4 离线评测已复跑，真实推理请求为 0。运行命令、数据口径、风险边界和下一阶段实验见 [P0.5 实施报告](P05_RUNTIME_PERSISTENCE.md)。

## P0.6 统一评测 · 2026-12-05

从 `2247b2b` 的 150 passed（28.00 s）开始，新增 15 项评测回归；最终 ext4 为 **165 passed（35.00 s）**，NTFS 为 **165 passed（29.87 s）**。仓库外结果共 92 行，其中离线 83 行、以往真实运行 9 行。本轮真实推理 0 POST。全历史/固定窗口/预算感知回放的关键事实为 142/106/142（分母 142），超限请求 38/19/0。新增留出集上 B1、B2、B3 的 MRR 为 .625、1、1，陈旧注入 2/10、2/14、0/12。两道代码题中基础与开放门禁均有两次错误完成，固定契约两次外部评分均通过。五个恢复样本中两个停在待核查，一个因外部改写验收失败，两个自动恢复成功。五题综合脚本的基础和完整系统外部成绩为 2/5、5/5。真实效果与实际费用待另行批准的配对试验。[逐臂证据、费用公式、复现命令与 P1 发布路线](P06_EVALUATION.md)

## P1.0 本地 Studio 集成 · 2026-12-06

起点为 `feat/p06-evaluation-harness` 的 `3ff6273`，其中 `708d3ca` 是评测实现提交，后续提交更新 README。检查时远程 `main` 为 `b4a80c1`，综合 PR #2 开放。原页面实跑和截图确认三栏、轮询、会话内多轮对话、工具、Diff、报告和记忆追溯均存在；服务只挂载一个 Session。原后端已有单调事件 ID、500 条保留和缺口标记。历史页缺少项目/Session 切换、游标落后提示、独立验收状态、Context 明细及持久化/评测浏览。旧报告中的固定 `verified` 字段无法回答外部改写后证据是否仍适用。公开多用户鉴权、完整持久事件和整会话重启恢复仍是后续工作。

从 `ed1e3b1` 取回历史 DocGuard 的 17 个跟踪文件，逐一比对 Git blob 后仅规范了 14 个文件末尾的多余空行，保留缺陷与全部验收断言。浏览器脚本复制故障起点，在 Chromium 中填入两个允许路径和 18 个原始 pytest 节点，调用真实 HTTP、AgentSession、ToolRuntime、Memory 与 Journal。实际观察如下。

| 检查 | 结果 |
|---|---|
| 外部运行原始检查 | 初态 4 failed、14 passed；只修改 `docguard/parser.py` 和 `docguard/resolver.py`，修复后 18 passed |
| 任务级验收与反馈 | 第 2 步首次验收退出 1，下一次模型输入含验收失败输出；第 4 步验收退出 0。报告有两条文件 Diff，Checkpoint 终态 `succeeded` |
| Context 与跨会话记忆 | 4 次修复请求的预算清单全部进入页面，Mock 实际用量缺失；第二个 Session 的首步注入两条记忆，可点击读取同项目 L0。外部再次修改源码后原报告保留 `accepted`，打开的页面自动显示 `invalidated`。第三个 Session 隔离三条陈旧候选 |
| 页面和归档 | 重载保留所选 Session，模拟断网与重连后同步成功；Chromium 未产生页面脚本异常。仪表盘逐行核对 P0.6 的 92 条索引（83 条离线、9 条历史导入），在 Verification 组打开独立评分与原始行 |
| 持久化与隔离 HTTP 回归 | 暂停后用新 Session 恢复，剩余额度延续；真实子进程在工具产生效果后退出，Web 返回 `waiting_review`，恢复请求返回 409，账本仍为一条。共享 SQLite 的另一工作区无法回读原项目 L0；普通观察引用还受 Session 限制 |

工程基线 **165 passed（34.87 s）**。最终 ext4 临时工作区 **173 passed（36.49 s）**，NTFS 临时工作区 **173 passed（34.01 s）**。新增 8 项 Studio 回归，并为已有跨版本重复读取用例增加原文引用断言。测试覆盖 CLI 与 Web 的同一固定契约、报告序列化、外部改写、未知效果、并发、来源过滤、结果格式和引用越界等。基线、最终完整套件及浏览器验收分别执行；结果属于确定性工程验证。P1.0 推理 POST 为 0，P0.6 真实模型配对仍待预算批准。截图、浏览器 JSON、测试日志、数据库与临时工作区保存在仓库外。[操作与复现](../INTERACTIVE_WORKFLOW.md) · [接口与架构](../architecture/TRACEAGENT_DESIGN.md) · [后续路线](../ROADMAP.md)
