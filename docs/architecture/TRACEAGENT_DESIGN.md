# TraceAgent 增量架构设计

## P1.0 Studio 实际调用链

`trace-agent --interface web` 与 `trace-agent-ui` 共享启动入口。标准库 HTTP 处理器通过 `Studio` 定位允许的工作区和稳定的浏览器会话句柄，`AgentWebApp` 将发送、暂停、取消和恢复委托给 `AgentSession`。同工作区共享进程内执行锁；恢复仍需通过 `Journal` 的独立写锁、身份、证据、契约与预算检查。一个项目可有多个 Session，每个 Session 可有多轮任务；只有显式指定 ID 的轮次产生 Checkpoint。恢复保留底层 Session ID，同时继续使用当前页面句柄。

| 读取接口 | 来源和语义 |
|---|---|
| `sessions`、`state?view=studio`、`report?turn=N` | 进程中的会话目录、轻量历史索引和按需读取的 TaskReport。原 `state` 仍支持完整报告 |
| `events?after=N`、`diff` | 每会话单调序号、轮次、步骤和运行状态；缺口与超前游标均可重同步。当前工作区 Diff 经 ToolRouter 读取 |
| `memory?layer=L0&offset=N`、`observation?ref=…&offset=N` | 固定项目 ID 约束 SQLite 节点、实体和关系；复用 ObservationStore 的 Session 引用和 MemoryService 的项目 L0 读取器 |
| `verification?turn=N` | 将独立验收及文件级证据与实时工作区指纹、Runtime 已知的失效记录核对，保留报告历史 |
| `checkpoints`、`checkpoint?id=…`、`resume` | `Journal.inspect()` 展示记录期限、额度、未知副作用和工作区变化；POST `resume` 由核心执行恢复 |
| `evaluation`、`evaluation?row=N` | 读取启动者指定的单个运行目录。原始行由结果索引中的路径、任务和策略定位 |

HTTP 使用同源检查、JSON 请求边界、静态资源白名单、CSP 和文本转义。响应过滤配置的 Provider 凭据、常见认证字段和私有推理字段；原文分页前先检查整段内容。服务用于同一受信用户的本地项目。命令和 pytest 使用宿主用户权限；检索隔离不能保护宿主免受项目代码读取。通用会话恢复、多人鉴权和持久事件回放留待后续阶段。[操作说明](../INTERACTIVE_WORKFLOW.md) · [阶段验证](../analysis/VALIDATION.md)

## 历史设计（P0 初期）

下文保留早期目标和备选技术。当前版本以各阶段实施记录及上面的调用链为准。

## 第二轮已落实的运行约束

`RuntimeState` 现在在 `AgentSession` 生命周期内保存，不随 `send` 的轮次结束重置。文件内容哈希快照为待验证文件与检查证据建立关联；检查作用域记为 `syntax`、`workspace_tests` 或保守的 `targeted_tests`。报告的 `verification_evidence` 保留仍与当前文件匹配的命令、文件及哈希。`verified` 是检查证据状态，不代表需求验收。不同 Session 不共享内存状态；同一 Session 并发 `send` 被拒绝。`AgentWebApp` 在实例生命周期内单调分配事件 ID，返回 `gap` 和最老可用 ID，便于后续换成持久事件存储。上述进程内状态在重启后不恢复；现有 SQLite schema 不变。后续设计仍需 Checkpoint、工作区跨进程锁和明确的任务验收标准。

## 边界与原则

以现有 `trace_agent` 包为核心。保留 `AgentSession` 的执行语义、`RuntimeState` 的 Verification Gate 和 `MemoryService` 的来源图。新能力先提供协议与适配器，保持 CLI/UI 使用同一核心。当前分支落地统一 Provider 消息契约和确定性 Mock，其他能力为设计，不代表已实现。选型证据见 [源码对照](../analysis/REFERENCE_COMPARISON.md)，待修缺陷见 [审查表](../analysis/CURRENT_AUDIT.md)。

## 目标调用链

```text
CLI / Web API
  → SessionService（任务生命周期、取消、并发策略）
  → AgentSession（循环、预算、状态转换）
  → ModelClient（统一响应；OpenAICompatible / Mock）
  → ToolRegistry + Policy → ToolRuntime / MCP Adapter
  → EventStore + CheckpointStore → SQLite
  → MemoryService（L0-L3 来源图，基于已提交事件构建）
```

本轮实现 `ModelMessage(content, tool_calls)`、`ModelToolCall(id, function)` 和 `ModelFunction(name, arguments)`，均为 frozen dataclass。OpenAIModelClient 将 SDK 消息转换为此契约，MockModelClient 直接返回同类对象；Session 的调用链不变。参数暂保留 JSON 字符串，由已有 Router 解析，以便坏参数仍进入工具错误观察。`model_dump()` 生成下一次模型请求所需的 role/content/tool_calls，不转发 SDK 扩展字段。

下一版拟在模型结果外封装 `usage/finish_reason/provider_metadata`。usage 缺失用 unknown，不能视为零；估算值与供应商计量分别存储。Provider 只做协议转换，不决定任务状态。协议使用 Python Protocol，不强制所有实现继承基类；新增错误类别前保留现有 Session 的 model_error 收束。当前契约只涵盖文本和函数工具调用，不声称支持多模态、Responses API 或流式。

任务状态建议为 `created → running → completed | failed | cancelled | budget_exhausted`；`running → awaiting_verification → running` 表示写入后待验证。每次状态转换记录原因、时间和事件序号。步骤、模型调用、工具调用、耗时与 Token 预算分别计数；达到上限时停止后续副作用并生成可解释报告。

上下文由系统指令、当前目标、最近对话、工具结果摘要和带来源的检索记忆组成。先估算 Token，再按优先级裁剪：保留当前用户目标与未完成工具调用，旧工具输出可摘要，历史摘要需保留来源事件 ID。压缩结果不得提升为“已验证事实”。

事件使用单调序号与 `run_id`，至少有 `task_started/model_requested/model_replied/tool_started/tool_finished/verification_required/task_finished`。拟新增 runs、run_events、checkpoints、tool_operations 表，保留原有记忆表，使用 schema_version 管理迁移；迁移前备份，测试旧库升级与回滚策略。事件和 checkpoint 同事务提交，记忆按事件序号幂等构建。L0 作为审计来源，L1–L3 为可重建派生数据。

副作用执行前提交 tool_started/operation intent，执行后提交结果。两次提交之间宕机时，operation 标 unknown；文件可比对前后哈希，外部命令不可简单重放。Checkpoint 保存消息快照、预算、RuntimeState 和最后提交事件序号；恢复先检查版本和文件状态。外部命令重试需显式决策或幂等证明。该方案不承诺跨数据库与外部进程的 exactly-once 执行。

Verification Gate 仍由 Runtime 控制。未来改为记录每次变更的文件哈希与验证命令、退出码、受测范围；命令名称匹配只能作为提示，不能单独作为充分的验证证据。失败或未知覆盖范围要在报告中准确展示。

任务结束与工作区验证分开：completed 代表本次任务达成完成门槛，verified 需绑定最后变更版本；取消/预算耗尽不清除尚未验证的 workspace revision。先复现审查 R2–R4，再引入此规则。取消时对未执行 tool_calls 补齐明确的取消观察，避免污染下轮请求。

工具 registry 统一 schema、权限等级、超时和审计字段。文件工具继续做路径检查；命令工具在 Docker 受控环境落地前仅用于可信本地工作区，Web 暴露前必须增加鉴权与命令权限策略。MCP 服务器工具需名称空间隔离，发现结果经用户/部署策略过滤后才传模型。Skills 只加载说明与明确资源，加载过程记录来源和版本。

Web P1 采用 FastAPI 异步任务接口与 SSE 事件流，UI 展示事件序号、工具调用、diff、验证证据和最终报告。服务重启后从 EventStore 拉取已持久事件，实时流仅传增量。单 Agent 的确定性测试、恢复和评测稳定后再增加 Multi-Agent 与 Kernel Agent。

## 验收门槛

每个 P0 模块需有无网络 Mock 测试、失败路径测试、可复现命令与中文学习文档；真实 Provider 单独 opt-in，不进入默认 CI。P1 涉及不可信代码的能力需独立验证容器权限、资源限制与超时。P2 Benchmark 固定任务集、环境镜像、评分脚本和种子，分别报告成功率、错误完成率、Token、耗时与调用次数。

## 方案取舍

继续使用 SQLite，因现有项目是单机执行且记忆已有稳定表结构；暂不引入 PostgreSQL/Redis。未来多用户并发需通过压测再决定迁移。继续保留同步 Runtime，先稳定契约与取消状态，P1 再采用 worker/async adapter，不能只把同步调用放进 async def。对工具先用显式 schema，自动反射是可选便利层，执行前仍必须校验。Context 首先实现确定性裁剪，再引入模型摘要并独立计费；摘要保留事件来源，不能覆盖原始证据。

## P2 实验约定

固定同一任务集、初始仓库快照、Provider/模型配置、预算和评分器，分别比较 Context 截断/压缩、Memory off/trace/full、Verification 开关、Checkpoint 故障恢复。逐项控制变量，若多个开关有交互，再设计组合实验。成功率=评分器通过任务数/总任务数；错误完成率=报告 completed 但评分失败数/报告 completed 数（同时报告分子分母）。Token 未知时单列缺失率；耗时用单调时钟，模型/工具调用分别计数。Mock 实验验证执行机制，不将其成功率外推为真实模型能力。
