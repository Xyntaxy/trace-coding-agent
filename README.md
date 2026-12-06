# Trace Coding Agent
一个运行在本地代码工作区中的编程智能体，具备自主工具调用、修改后强制验证，以及可回溯到原始执行证据的 L0–L3 分层记忆。

## 实现与验收

运行时支持调用方指定的 Task Contract、按预算构建模型上下文、按源码版本核查历史记忆，以及从单个未结束轮次的 Checkpoint 恢复。P0.1、P0.2 已通过真实模型代码修复验收。P0.3–P0.6 的机制对照使用离线脚本；上下文和记忆对真实模型用量及任务表现的影响、首次契约失败后的自主修复仍待配对实验。详见[阶段评测与能力边界](docs/analysis/P06_EVALUATION.md)。

- [源码审查与模块对照](docs/analysis/CURRENT_AUDIT.md)
- [参考源码与复用判断](docs/analysis/REFERENCE_COMPARISON.md)
- [增量架构设计](docs/architecture/TRACEAGENT_DESIGN.md)
- [路线图](docs/ROADMAP.md)
- [Provider 学习文档及面试问答](docs/learning/MOCK_PROVIDER.md)
- [实际运行记录](docs/analysis/VALIDATION.md)

安装依赖后，可在仓库根目录执行不需要 API Key 的例子：

```powershell
$env:PYTHONPATH = 'src'
python examples/mock_provider_demo.py
```

例子使用临时工作区，经历文件写入、提前完成被门禁拦截、Python 语法检查、最终报告，
同时记录 SQLite 记忆。它验证本地执行机制；真实模型能力需独立评测。

项目没有使用 LangChain、LlamaIndex、OpenAI Agents SDK 或 AutoGen 等 Agent 框架。Agent Loop、Session 上下文、Tool Router、运行时约束、任务报告和记忆构建均在仓库内实现；模型通过 OpenAI-compatible Tool Calling 接口参与推理，本地 Runtime 负责真正的文件访问、代码修改和命令执行。

GitHub：<https://github.com/Xyntaxy/trace-coding-agent>

## 项目概览

Trace Coding Agent 接收一项自然语言编程任务，在指定的本地 Workspace 中检查项目、搜索代码、修改文件并运行测试。任务结束后，界面给出代码 Diff、测试结果和完整工具轨迹。下一次处理同一项目时，Agent 可以检索此前形成的项目记忆，并沿来源关系查看这条记忆对应的原始修改和命令结果。

项目提供两个操作入口：Terminal REPL 适合直接在命令行连续输入任务，Web UI 适合观察执行过程和演示。两者调用同一个 `AgentSession` 和同一组本地工具，拥有相同的代码编写能力；区别只在交互和信息呈现方式。

一轮任务按下面的路径执行：

```text
用户任务
  → 检索当前 Workspace 的历史证据
  → 模型选择本地工具
  → Runtime 执行并返回结构化结果
  → 模型根据结果继续操作
  → 修改后验证门控
  → 生成 TaskReport
  → 构建 L0–L3 记忆与来源关系
```

每次文件修改和命令执行都由本地 Runtime 完成。代码 Diff、文件哈希、命令、退出码、测试输出和错误随 TaskReport 保存，并为后续记忆提供来源。

## 核心功能

| 能力 | 实现方式 | 可观察结果 |
|---|---|---|
| 自主编程闭环 | 模型原生 Tool Calling + 本地 Agent Loop | 文件读取、搜索、修改、命令执行连续完成 |
| 修改后强制验证 | Runtime 跟踪待验证状态，拒绝未验证的完成声明 | TaskReport 标记 `verified`、`failed` 或 `unverified` |
| 多轮 Session | 同一进程保存用户、Assistant、Tool Call 和 Tool Result | 可以自然追问“刚才修改了什么” |
| 跨 Session 记忆 | SQLite + FTS5/BM25 + L0–L3 图关系 | 新 Session 可以召回此前经过验证的项目事实 |
| 证据回溯 | `DERIVED_FROM`、`SUMMARIZES`、`VERIFIES` 等关系边 | 高层结论可以展开到原始工具结果 |
| 本地安全边界 | Workspace 路径隔离、超时、输出截断、保留目录保护 | 文件工具限制访问路径；Shell 子进程使用当前 OS 用户权限 |
| 过程可视化 | Web UI 实时轮询执行事件和结构化报告 | 实时步骤、工具参数、耗时、Diff 和记忆来源同屏显示 |
| 可重复演示 | 固定错误样例、独立 Git 基线和环境检查脚本 | 每次从 `2 failed, 1 passed` 的相同状态开始 |

## 设计重点

### 1. 自行实现的 Agent Runtime

模型只负责提出动作，不直接接触文件系统。`AgentSession` 维护上下文并驱动 Agent Loop，`ToolRouter` 校验工具参数，Runtime 在固定 Workspace 内执行操作，再把结构化 Tool Result 写回上下文。

```mermaid
%%{init: {'theme':'base','themeVariables':{'primaryColor':'#f3f4f2','primaryTextColor':'#202124','primaryBorderColor':'#70757a','lineColor':'#6b7075','clusterBkg':'#fafafa','clusterBorder':'#a8adb1','secondaryColor':'#ecefed','tertiaryColor':'#ffffff','fontFamily':'Arial, sans-serif'}}}%%
flowchart LR
  U[用户] --> UI[Terminal REPL / Web UI]

  subgraph CORE[Local Agent Runtime]
    S[AgentSession<br/>历史与上下文]
    A[Agent Loop<br/>解析 · 路由 · 终止]
    R[Tool Router]
    G[Runtime Guard<br/>路径 · 超时 · 验证 · 取消]
    UI --> S --> A --> R
    G -.约束.-> A
    G -.约束.-> R
  end

  A <-->|Tool Calling| L[OpenAI-compatible LLM]
  R --> T[7 个本地工具]
  T <--> W[(Local Workspace)]
  T -->|Tool Result| S

  subgraph MEMORY[Traceable Memory]
    M[Memory Service<br/>记录 · 归纳 · 检索]
    D[(SQLite + FTS5<br/>L0–L3 Graph)]
    M <--> D
  end

  S -->|任务轨迹| M
  M -->|召回证据| S
```

一次模型或工具调用失败不会让整个 Session 失效。错误会形成任务报告并保留为 L0 证据，用户可以继续发送下一项任务。相同动作连续失败时，Runtime 会注入重复失败警告；最大步骤数提供最终终止边界。

### 2. 修改后验证门控

`write_file` 或 `replace_text` 成功后，当前任务进入“待验证”状态。如果模型直接宣布完成，开放门禁会要求它运行可识别的验证命令。针对已改文件的语法检查可以满足该门禁。调用方指定 Task Contract 时，运行时会独立检查允许修改的范围、固定验收条件及当前文件指纹。

验证关系精确指向本轮代码变更：

```text
L1 successful_command ──VERIFIES──> L1 code_change
                                      ├─ before_hash
                                      ├─ after_hash
                                      └─ unified diff
```

失败测试会被记录，但不会晋升为“项目的有效测试命令”。模型错误和取消任务只保留 L0，不进入默认的高层记忆检索。

### 3. L0–L3 分层可追溯记忆

记忆默认存储在 Workspace 的 `.trace-agent/memory.db`。SQLite 同时承担事务存储、关系图和 FTS5/BM25 全文检索，无需部署外部向量数据库。

| 层级 | 保存内容 | 构建规则 |
|---|---|---|
| L0 原始证据 | 用户任务、Tool Call、Tool Result、最终回答 | 执行过程中追加，不改写原始结果 |
| L1 原子记忆 | 代码 Diff、前后哈希、成功/失败命令和工具错误 | 从结构化 L0 确定性提取 |
| L2 任务情节 | 任务目标、涉及文件、命令和状态 | 每轮任务结束后归纳 |
| L3 项目知识 | 已验证的测试命令和项目约定 | 仅从可靠执行证据晋升 |

```mermaid
%%{init: {'theme':'base','themeVariables':{'primaryColor':'#f3f4f2','primaryTextColor':'#202124','primaryBorderColor':'#70757a','lineColor':'#6b7075','clusterBkg':'#fafafa','clusterBorder':'#a8adb1','secondaryColor':'#ecefed','tertiaryColor':'#ffffff','fontFamily':'Arial, sans-serif'}}}%%
flowchart TB
  L3[L3 项目知识<br/>已验证约定]
  L2[L2 任务情节<br/>目标 · 文件 · 命令 · 状态]
  C[L1 代码变更<br/>Diff · 前后哈希]
  V[L1 成功验证<br/>命令 · 退出码]
  L0[L0 原始证据<br/>任务 · Tool Call · Tool Result]

  L3 -->|DERIVED_FROM| V
  L2 -->|SUMMARIZES| C
  L2 -->|SUMMARIZES| V
  C -->|DERIVED_FROM| L0
  V -->|DERIVED_FROM| L0
  V -->|VERIFIES| C

  F([File]) -.关联.-> C
  CMD([Command]) -.关联.-> V
  T([Test]) -.关联.-> V
  E([Error]) -.关联.-> L0
```

检索限定在当前项目，先从 L1–L3 中执行 FTS5/BM25 召回，再结合实体匹配、验证状态、层级和时效性排序，最后沿图关系回溯 L0。默认只向模型注入少量带来源 ID 的记忆；当前代码和历史记忆冲突时，以当前工具证据为准。

### 4. 结构化 TaskReport

每轮任务都会生成 `TaskReport`，主要包含：

- Session ID、任务轮次、状态和耗时；
- 每次工具调用的名称、参数、结果和错误；
- 本轮修改文件及 Unified Diff；
- 成功验证命令和验证状态；
- 检索到的记忆节点、分数、实体与来源路径；
- 模型错误、取消或达到步骤上限等终止原因。

终端、Web UI 和自动化评测读取同一个报告对象，不需要从自然语言回答中反向解析执行结果。

## 本地工具

| 工具 | 功能与约束 |
|---|---|
| `list_files` | 递归列出 Workspace 文件，过滤运行时保留目录 |
| `read_file` | 读取 UTF-8 文本文件，拒绝越界路径 |
| `read_observation` | 按字符偏移分页读取已归档的历史工具结果 |
| `search_code` | 按关键词搜索代码，返回文件、行号和匹配内容 |
| `write_file` | 创建或覆盖文件，返回前后哈希和 Diff |
| `replace_text` | 只替换唯一匹配片段；不存在或多处匹配时拒绝写入 |
| `run_command` | 在固定 Workspace 中运行测试或其他命令，支持超时和输出截断 |

## 安装

要求 Python 3.11 或更高版本。

```powershell
git clone https://github.com/Xyntaxy/trace-coding-agent.git
cd trace-coding-agent
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

配置支持 OpenAI-compatible Tool Calling 的模型：

```powershell
$env:OPENAI_API_KEY="你的 API Key"
$env:OPENAI_MODEL="模型名称"
```

使用兼容网关时设置：

```powershell
$env:OPENAI_BASE_URL="https://example.com/v1"
$env:OPENAI_TIMEOUT="120"
$env:OPENAI_MAX_RETRIES="2"
```

API Key 只从环境变量读取。`.env`、Workspace 内容、运行轨迹和记忆数据库均由 Git 忽略。

## 快速开始

Web UI 和 Terminal REPL 是同一个 Agent 的两种入口：

| 入口 | 适合场景 | 是否能修改代码 | 执行过程 |
|---|---|---|---|
| Web UI | 项目演示、查看实时轨迹和记忆证据 | 可以 | 页面分区显示对话、Tool Call、Diff 和 TaskReport |
| Terminal REPL | 本地开发、快速连续输入任务 | 可以 | 工具调用和最终结果直接打印在终端 |

无论选择哪种入口，`--workspace` 都决定 Agent 实际读取和修改的目录。模型通过 `read_file`、`search_code`、`write_file`、`replace_text` 和 `run_command` 操作该目录。

### Web UI

```powershell
trace-agent --interface web --workspace .\workspace --memory full
```

服务默认监听 `127.0.0.1:8765`。左栏选择工作区、Session 和历史任务，中栏提交任务，右栏按轮查看执行轨迹、Context、Memory、独立验收和 Checkpoint。主工作区可用 `--evaluation-dir` 浏览已有离线或真实模型归档。命名 pytest 契约及可选 Checkpoint ID 在输入框下方设置。DocGuard 浏览器演示使用本地 Mock 和真实 pytest。[操作与复现](docs/INTERACTIVE_WORKFLOW.md)

### Terminal REPL

```powershell
trace-agent --interface terminal --workspace .\workspace --memory full
```

启动后终端会出现任务输入提示。直接输入自然语言任务并回车，例如：

```text
检查项目，修复订单折扣计算错误，并运行完整测试。
```

Agent 随后在 `--workspace` 指定的目录中读取和修改文件，并把工具调用、测试输出和最终回答打印在当前终端。它不需要打开浏览器。如果命令总是进入网页端，请检查启动参数是否仍写着 `--interface web`；将其明确改为 `--interface terminal` 即可。

REPL 本地指令不会发送给模型，也不会写入用户任务记忆：

| 指令 | 作用 |
|---|---|
| `/status` | 查看 Session、轮次、Workspace 和步骤上限 |
| `/tools` | 列出模型可调用的工具 |
| `/memory` | 查看记忆模式、项目标识和数据库位置 |
| `/diff` | 查看 Workspace 当前 Git Diff |
| `/report` | 查看最近一轮报告；`/report json` 输出 JSON |
| `/quit` | 正常关闭 Session |

也可以直接运行一次性任务：

```powershell
trace-agent "检查项目、修复错误并运行测试" --workspace .\workspace --memory full
```

记忆模式包括：

```text
full   记录 L0，构建 L1–L3，并在后续任务中检索
trace  只保存 L0 原始轨迹
off    关闭记忆
```

## 可复现演示：订单折扣修复

仓库提供固定错误样例。准备脚本会重建 `workspace/demo`、创建独立 Git 基线，并确认初始测试结果为 `2 failed, 1 passed`：

```powershell
.\scripts\prepare_demo.ps1
.\scripts\check_demo.ps1
trace-agent --interface web --workspace .\workspace\demo --memory full
```

在 Web UI 中依次输入：

```text
检查项目并运行测试，定位订单折扣计算错误，先不要修改代码。
```

```text
刚才具体是哪个函数有问题？为什么它会同时影响 pricing 和 order 的测试？
```

```text
根据刚才的诊断修复折扣计算，并运行完整测试。
```

前两轮展示诊断和 Session 内短期上下文，第三轮展示真实文件修改、Diff 和强制验证。随后停止服务但不要重新准备 Workspace，再次启动并输入：

```text
继续为折扣计算增加非法折扣率校验：折扣率必须位于 0 到 1 之间。补充测试并运行完整测试。
```

新 Session 会检索上一阶段形成的长期记忆。Web UI 可以展开召回节点，查看 `L3/L2/L1 → L0` 的来源链、验证状态以及 File、Command、Test、Error 等实体。

完整录制流程见 [`docs/DEMO_GUIDE.md`](docs/DEMO_GUIDE.md)。

## 测试

```powershell
python -m pytest -q
```

测试覆盖工具读写和路径边界、Agent Loop、修改后验证、Session 多轮上下文、任务报告、Web API、L0–L3 构建、项目隔离、失败证据隔离、跨任务检索和来源图回溯。

在 Ubuntu 的开发环境中，可从仓库根目录运行五组离线对照。需要完整 Git 历史和区分大小写的临时文件系统；结果写入仓库外的新目录。

```bash
run=$(mktemp -d)
PYTHONPATH=src python scripts/evaluate.py offline --output "$run/results"
```

逐项结果保存在 `results.jsonl` 和 `results.csv`，按策略的汇总保存在 `summary.json`。离线运行无需模型凭据。

## 上下文预算与离线回放

对每条模型线路可设 `TRACE_CONTEXT_WINDOW`（默认 32768）、`TRACE_MAX_OUTPUT_TOKENS`（2048）和 `TRACE_CONTEXT_MARGIN`（256）。窗口减去输出预留和安全余量即单次输入上限。默认值是本地运行配置，请按所用模型的实际限制设置。Chat Completions 请求使用 `max_completion_tokens`。

`/report json` 或 `result.report.context_steps` 可查看每步实际选择、分项估算、历史引用和 Provider 用量差值。`read_observation` 可以按字符偏移取回被压缩的原观察。运行 `PYTHONPATH=src python scripts/context_replay.py --compare` 可在 Linux 临时工作区对比原版 `50724c8`、固定八组窗口及当前策略，并核对关键事实保留率。参见[上下文实施审查](docs/analysis/P03_CONTEXT_MEMORY_AUDIT.md)和[评测记录](docs/analysis/VALIDATION.md)。

## 项目结构

```text
trace-coding-agent/
├─ src/trace_agent/
│  ├─ agent.py          # Agent Loop 与运行状态
│  ├─ session.py        # 多轮 Session 与 TaskReport
│  ├─ tools.py          # 本地工具和 Workspace 边界
│  ├─ memory/           # L0–L3 构建、检索与图回溯
│  ├─ cli.py            # CLI 与终端 REPL
│  ├─ ui.py             # 本地 Web 服务
│  └─ web/              # Web UI 静态资源
├─ tests/               # Runtime、记忆、Session 与 UI 测试
├─ examples/order_demo/ # 可重复的订单折扣错误样例
├─ scripts/             # 演示准备与环境检查脚本
└─ docs/                # 技术设计、交互流程和验收记录
```

## 当前边界

- Studio 可切换启动者指定的工作区与多个 Session，同一服务内每个工作区同时执行一个任务；
- L1–L3 采用确定性规则构建，尚未进行复杂代码语义抽取；
- FTS5/BM25 检索权重是可解释基线，尚未在大型任务集上调优；
- `run_command` 具备固定工作目录、超时和输出限制，但不等同于操作系统级容器沙箱；
- `replace_text` 面向精确文本替换，尚未实现通用 Unified Diff Patch；
- 实际执行速度取决于所选模型及其 Tool Calling 网关，因为一次任务通常包含多轮“模型—工具—观察”交互。

## 延伸文档

- [`docs/TECHNICAL_DESIGN.md`](docs/TECHNICAL_DESIGN.md)：运行时、记忆图和安全边界
- [`docs/INTERACTIVE_WORKFLOW.md`](docs/INTERACTIVE_WORKFLOW.md)：Session、REPL 与 Web 数据流
- [`docs/DEMO_GUIDE.md`](docs/DEMO_GUIDE.md)：演示录制流程
- [`docs/E2E_VALIDATION.md`](docs/E2E_VALIDATION.md)：端到端验证记录
- [`docs/INTERACTIVE_API_VALIDATION.md`](docs/INTERACTIVE_API_VALIDATION.md)：交互接口验收记录
