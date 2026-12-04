# P0.1 · Magpie 真实模型端到端验收

2026-12-04，Ubuntu 24.04.3。计算器和订单两个独立工作区均经真实模型自主修改，外部复测分别为 1 passed 和 3 passed。两次都是第一次编辑即通过。修复失败后的二次编辑只有离线脚本实验证据。全轮从客户端向 Magpie 发出 20 次推理 POST，其中 19 次 HTTP 200、1 次 HTTP 401。19 个有用量的响应合计 30,182 tokens。网关内部的转发次数、供应商账单与费用未知。

## 基线与运行方式

原 NTFS 检出只有一个 worktree，分支 `fix/p0-runtime-correctness`，HEAD `d7eb582`，无 remote 或 upstream。实验起点含上一轮的 `tools.py` 搜索顺序修复和 `VALIDATION.md` 记录。复用 `~/.local/share/traceagent/venv-ubuntu.pg2VbX`，Python 3.13.11、openai 2.54.0、pytest 8.4.2，`pip check` 通过。依赖来自 `pyproject.toml`。

`bootstrap.create_session` 从 `Settings.from_env` 构造 `OpenAIModelClient`、`ToolRouter(ToolRuntime)` 和 `MemoryService`。`AgentSession.send` 将系统提示、检索记忆、用户任务和历史传给 Provider，附六个函数 schema 和 `tool_choice=auto`。Provider 将响应转成 `ModelMessage`；Session 按调用 ID 执行工具，把返回 JSON 加入下一次请求。`RuntimeState` 比较工具前后的文件快照，匹配检查命令和文件哈希。模型发出最终回答时，工作区仍待验证就追加提醒；满足门禁或遇到错误、步数上限时生成 `TaskReport`，并调用 `finish_task` 结束 SQLite 记录。REPL 和 Web 共用此核心。本轮通过 `create_session` 与 `send` 运行真实任务。

先匿名 GET `http://127.0.0.1:3425/v1/models`，返回 200 和 165 个 ID。网关首页标示 Magpie 0.1.5365，并列出 `/v1/chat/completions` 和 `/v1/responses`。实测成功的协议是前者的非流式文本与函数调用；Responses 只核对了公告，没有发送推理请求。使用原 `OPENAI_BASE_URL`、`OPENAI_MODEL`、`OPENAI_TIMEOUT=65`、`OPENAI_MAX_RETRIES=0`。进程内为 SDK 提供非秘密占位字符串，成功线路在这一条件下可用。首次固定线路返回 401，错误具体来自哪一层未定位。随后所有推理均在同一 localhost 网关选用另一固定模型 ID，响应中的 model 与请求一致。

每个任务使用仓库外新建的 ext4 工作区。修复任务只复制原示例 Python 文件，并在基线前加入固定 `pytest.ini`，使 `python -m pytest -q` 自动发现原有 `*_check.py`。测试文件和发现配置在任务前后按字节对比，两个工作区均一致。外部进程在任务前后各独立执行一次同一套测试。对每次 POST 发送前记录序号，限制目标 URL 和总数，禁用 SDK 重试。用 HTTP 响应中的 usage 对账，日志不含请求头和凭据。按请求序号核对，已有工具结果的 ID 均进入了下一次发出的上下文。

## 实际调用记录

表中时间为 `send` 的实测墙钟时间，Token 分列为输入 / 输出 / 总计。HTTP 错误未提供用量。工具“运行成功”与 pytest 退出码单独统计。

| POST 序号 | 线路与任务 | 任务状态 / 验证状态 | 模型请求 / 工具调用 | Token | 秒 |
|---|---|---|---:|---:|---:|
| 1 | `openai/gpt-5.4-mini`，读取随机标记 | `model_error / not_required`，401 `invalid_api_key` | 1 / 0 | 未返回 | 5.32 |
| 2–3 | `volcengine/doubao-seed-2.1-lite`，读取另一随机标记 | `completed / not_required`，回答与文件逐字相符 | 2 / 1 | 2,053 / 105 / 2,158 | 6.70 |
| 4–9 | 同上，诊断、修复计算器并运行原测试 | `completed / verified` | 6 / 6 | 9,116 / 496 / 9,612 | 19.19 |
| 10–15 | 同上，诊断、修复订单折扣并运行原测试 | `completed / verified` | 6 / 9 | 11,096 / 661 / 11,757 | 13.68 |
| 16–19 | 同上，写入后尝试结束，收到门禁提醒则检查 | `completed / verified`，证据范围为 `syntax` | 4 / 2 | 5,146 / 344 / 5,490 | 7.74 |
| 20 | 同上，先写文件再验证，限制为一步 | `step_limit / unverified` | 1 / 1 | 996 / 169 / 1,165 | 3.01 |

每个响应的 total_tokens，按 POST 序号分组：`未知`；`1044, 1114`；`1077, 1306, 1445, 1665, 1934, 2185`；`1062, 1299, 1737, 2244, 2556, 2859`；`1124, 1350, 1458, 1558`；`1165`。已返回的输入合计 28,407，输出合计 1,775。账本达到 20 后结束本轮。

## 任务证据

| 工作区 | 初始状态、工具动作与检查结果 | 持久化证据 |
|---|---|---|
| 两次读取探针 | 各只有新生成的 `marker.txt`。第一条线路未返回推理内容。第二条线路 `read_file` 一次，在第二次推理中按文件回答。均未修改代码 | 失败探针 L0=2，重新打开后召回 0；成功探针 L0=4、L2=1，召回 1 |
| 计算器 | 原实现 `a * b`。Agent 运行 pytest 得到 `12 != 3`，列目录、读取实现和测试，以 `replace_text` 仅将 `calculator.py` 改为除法，再次运行 pytest。工具为命令 2、列目录 1、读文件 2、替换 1。独立复测从 1 failed 到 1 passed | L0/L1/L2/L3 为 14/3/1/1，`VERIFIES` 1 条，重新打开后召回 5 条 |
| 订单 | 初始两处断言失败，零折扣通过。模型列目录、读文件 5 次、运行 pytest，得到 165 对 135 和 120 对 80，再以 `replace_text` 仅将 `pricing.py` 中的加折扣改为减折扣，复跑 pytest。独立复测从 2 failed、1 passed 到 3 passed | L0/L1/L2/L3 为 20/3/1/1，`VERIFIES` 1 条，重新打开后召回 5 条 |
| 提前完成 | 空目录起步。第 1 步 `write_file` 写入 `answer.py`，第 2 步模型尝试结束。第 3 次请求中已有门禁提醒，随后 `run_command` 编译 `answer.py` 返回 0，第 4 步才完成。仅验收此处的语法门禁 | L0/L1/L2/L3 为 6/2/1/1，有 `VERIFIES` 边 |
| 一步预算 | 空目录起步。`write_file` 写入 `pending.py` 后步数耗尽，没有成功检查，无验证证据。文件保留在实验工作区 | L0/L1/L2 为 4/1/1，L3=0，无 `VERIFIES`，重新打开后召回 2 条 |

实测六个 SQLite 库 `quick_check` 均为 `ok`。两个修复报告的证据作用域是 `workspace_tests`，命令为 `python -m pytest -q`；门禁探针为 `python -m compileall -q answer.py`。已逐文件比对报告哈希和最终文件 SHA-256。修复成功的判定还使用了冻结断言和外部复测。实验没有验证所有输入上的业务正确性。

## 故障对照与工程修复

- 两个真实修复都消费了**初始故障**反馈。首次编辑即通过，真实线路上未出现“错误修复 → 再次失败 → 二次修复”。独立的脚本 Mock 对照在计算器副本上完成了这一序列，先改为加法、pytest 退出 1、提前完成被拦截，再改为除法、pytest 退出 0。可证明运行时能传递反馈，模型自主二次修复能力仍待实验。
- 本地直接输入不完整 JSON 得到 `ok=false`。真实子进程睡眠 2 秒，设置工具超时 1 秒，约 1.00 秒后返回结构化超时。用 `httpx.MockTransport` 注入读取超时，SDK 禁重试后只尝试一次，Session 报告 `model_error / APITimeoutError`。真实网关本轮观测到 401，未自然触发超时或非法工具调用。
- **实际修复**：成功的网关响应提供 usage，但原 `OpenAIModelClient` 在统一消息转换时丢失了它。现在保留可选 `ModelUsage`，`TaskReport.model_usage` 按本轮 `complete()` 调用顺序输出；缺失用量或模型异常的步骤为 `null`。数值不进入回送模型的消息。最后两个真实任务的全部 5 条报告用量已与原始 HTTP response usage 三项逐一对齐。此前任务的用量来自 HTTP 观测。SDK 内部重试的计数仍需由传输层承担。
- **回归**：修改前完整套件 `66 passed in 3.79s`；新增用例修复前 `2 failed`，修复后 `2 passed`，最终全量 `68 passed in 3.89s`。用例覆盖响应含 usage、响应缺 usage、消息不夹带计量字段、跨轮清零，以及异常前的已知用量保留。现有离线 Mock 示例复跑成功，4 次 Mock 调用、2 次工具调用，仅验证语法。

## 交付与复核

本轮修改 `src/trace_agent/llm.py`、`runtime.py`、`session.py`、`tests/test_mock_provider.py`；追加既有 `docs/analysis/VALIDATION.md`；新增本报告与 [P0.1 后续开发路线](P01_NEXT_STEPS.md)。`src/trace_agent/tools.py` 的未提交改动来自上一轮。样例源码与测试保持原故障起点。

本机证据目录为 `~/.local/state/traceagent/p01-mhwLSBQl/`。`requests.jsonl` 是发送账本；`probe.json`、`probe-v2.json`、`calculator-v2.json`、`order-v2.json`、`gate-v2.json`、`limit-v2.json` 含任务原文、逐步调用、响应模型、用量和结果；`*-before.log`、`*-after.log` 是独立复测，各工作区 `.trace-agent/memory.db` 为持久化证据。`baseline.log`、`red.log`、`green.log`、`final.log` 记录工程测试，`fault-controls.json`、`provider-timeout.json`、`scripted-repair.json` 记录本地故障对照。实验目录留在仓库外。
