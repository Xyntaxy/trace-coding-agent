# 交互式 Agent 工作流

## 启动

配置 `OPENAI_API_KEY` 与 `OPENAI_MODEL` 后，在项目根目录执行：

```powershell
trace-agent --workspace .\workspace --memory full
```

未指定任务时，统一入口会在终端显示选项：`1` 进入 Chat REPL，`2` 启动本地 Web UI。Web 服务
只输出访问地址，不主动调用或控制浏览器。自动化脚本可使用 `--interface terminal` 或
`--interface web` 跳过选择。

REPL 持有一个 `AgentSession`。Studio 可为同一项目建立多个 Session，或切换启动时指定的工作区。同一 Session 跨轮保留历史、未验证修改及未完成契约。新 Session 使用独立的执行状态，可以检索同项目已持久化的记忆。

## 一轮任务的执行路径

```text
用户输入
  → 检索当前 Workspace 的长期记忆
  → 将用户消息加入 Session Context
  → 模型返回 Tool Call
  → Tool Router 执行本地工具
  → Tool Result 写回 Context 与 L0 轨迹
  → 模型继续调用工具或返回答案
  → 验证门控检查代码修改是否经过真实命令验证
  → 构建 TaskReport，并归纳 L1–L3 记忆
```

用户随后输入的新任务会沿用已有 Context。模型请求暂时失败时，本轮生成
`status=model_error` 的报告，Session 保持可用。

## 本地控制指令

`/help`、`/status`、`/tools`、`/memory`、`/diff`、`/report` 和 `/quit` 由 REPL 本地分发，不占用模型
请求，也不会混入用户任务记忆。`/diff` 通过受控的 `run_command` 工具在 Workspace 中执行
`git diff --no-ext-diff`，因此仍遵守固定工作目录、超时和输出截断规则。

## Web UI 数据流

从项目根目录启动。额外工作区和评测目录均为可选参数，由启动者指定。

```bash
trace-agent-ui --workspace ./workspace --studio-workspace /path/to/another/project \
  --evaluation-dir /path/to/evaluation-run
```

1. 在左栏选择工作区或新建会话。同一工作区在本服务中同时只执行一个任务。浏览器标签页会记住选中的 Session；刷新或断线后重新读取状态，未完成的 POST 不会自动重发。会话目录和最近 500 个事件保存在服务进程内，超过保留范围时页面显示新的起始序号。
2. 在输入框下展开「任务契约与持久化」。可选开放门禁、只读契约或固定 pytest 节点。代码修复需逐行输入允许修改的相对文件名和 `file.py::test_name`。需要跨进程恢复时，在发送前填写新的 Checkpoint ID。发送后，实时轨迹显示执行轮次、步骤及工具结果；选择历史任务可查看当轮改动。工作区总 Diff 来自当前 Git 跟踪的未暂存修改。
3. **Context** 按实际请求展示 `context_steps`、来源估算、Provider 用量、压缩、保留与引用。缺少用量时显示「未提供」。**Memory** 展示当次检索排名、来源核查、筛选决定和实际注入；下方按层分页浏览当前项目的节点、实体与出边。点击「回读」查看 L0 或归档原文。L0 引用受项目约束，普通观察引用受 Session 约束。
4. **验收** 同屏展示运行结束时的报告和检查时的证据状态。展开尝试可查看命令、输出、文件和指纹。打开面板时及空闲期间约每五秒核查一次，亦可手动刷新。无契约任务可能显示 `completed` 与 `unspecified`。已验收文件变化后，历史报告保留原值，当前状态可变为 `invalidated`。
5. **Checkpoint** 展示当前工作区的持久化任务、剩余额度和中断游标。运行中可请求暂停，在安全边界生效。用原 Session 或新建空 Session 选择「恢复」。`waiting_review` 显示未知操作和文件变化，需要操作者核查；服务端也会拒绝恢复。换进程后只恢复 P0.5 支持的未结束轮次。检查点列表可手动刷新。
6. **评测** 从主工作区打开指定运行目录，选择实验组和任务，展开配置、独立评分、计量与关联原始行。优先读取 `results.jsonl`，亦支持 `results.csv` 的标量摘要。聚合来自 `summary.json`。未配置目录时显示空状态。历史 Magpie 结果与离线脚本分别标记。

### DocGuard 浏览器验收

从工程根目录，在已安装 `.[dev]` 的 Python 环境运行。浏览器脚本额外使用 Python Playwright 和 Chromium；可传 `--chrome /path/to/chrome` 使用本机浏览器。也可用 `python -m playwright install chromium` 安装配套浏览器。运行目录须为新目录，位于仓库外。若已有 P0.6 结果，将其目录传入 `--evaluation-dir` 可同时检查仪表盘。

```bash
python -m pip install playwright
export PYTHONPATH="$PWD/src" PYTHONDONTWRITEBYTECODE=1
run=$(mktemp -d)
python scripts/studio_smoke.py --output "$run/docguard-run" --chrome /usr/bin/google-chrome
python -m pytest -q --basetemp "$run/tests" -o "cache_dir=$run/cache"
```

脚本从 `examples/doc_guard_demo` 复制历史故障夹具至独立工作区，枚举原始检查，驱动 Chromium 填写契约、发送任务、切换 Session、回读来源并断线重连。`browser.json` 与 PNG 位于 `--output` 目录；同目录的 SQLite、签名材料和工作副本仅供本地核查。

## 结构化结果

每次 `AgentSession.send()` 都返回 `AgentResult`。其中 `report` 是 `TaskReport`，主要字段包括：

- `session_id`、`turn`、`task` 和 `status`；
- `steps`、`started_at` 和 `finished_at`；
- 每次工具执行的名称、参数、结果和错误；
- 本轮改动文件与成功验证命令；
- 最终回答和模型错误。

```python
result = session.send("修复配置解析并运行测试")
print(result.report.to_json())
```

该对象可直接作为后续 Web UI 的任务详情数据，也可用于自动评测和演示中的执行证据展示。

## 推荐演示顺序

1. 用 `/status`、`/tools` 和 `/memory` 展示运行边界；
2. 输入一个需要搜索、修改和测试的任务；
3. 用 `/diff` 查看实际代码变化；
4. 追问上一轮涉及的文件，展示短期上下文；
5. 输入相关新任务，观察长期记忆检索；
6. 用 `/quit` 正常结束 Session。
