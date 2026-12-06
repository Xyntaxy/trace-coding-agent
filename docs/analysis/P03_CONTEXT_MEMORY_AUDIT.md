# P0.3 开发前审查 · 上下文与分层记忆

截至 2026-12-04，审查对象为 `d7eb582` 上尚未提交的 P0.2 工作树。以下分别标出源码行为、实际复现及尚缺证据的收益假设。参考架构中的 Context Manager、持久事件和 Checkpoint 都仍是规划。当前调用链以 `session.py` 和 `memory/` 实现为准。[历史设计](../TECHNICAL_DESIGN.md)、[增量架构](../architecture/TRACEAGENT_DESIGN.md)、[P0.2 实施报告](P02_TASK_ACCEPTANCE.md)

## 一次模型请求实际带了什么

1. `bootstrap.create_session` 建立一个 Session、六工具路由和可选 MemoryService。Session 创建时只放入运行规则和当前平台 shell 提示。每个 `send` 建立一条新的记忆任务，重新核对工作区并处理未完成契约。旧设计文档中的“每轮新建 RuntimeState”已经过时。
2. 检索在每次 `send` **开始时执行一次**，查询文本是当前用户输入。`full` 模式若命中，把检索结果格式化为 `[RETRIEVED PROJECT MEMORY]` 的 system 消息，附“以当前证据为先”的文字提示。之后追加契约描述或前一契约结束提示，再追加本次 user 消息。契约描述含类型、允许文件、必选检查、是否须改动及验收次数；实际判定由 Runtime 持有的契约完成。
3. 每次 `complete` 传整个累计的 `messages`，并单独附六个函数 schema 与 `tool_choice=auto`。模型的文本或多个带 ID 的函数调用按 assistant 消息保存；工具依次执行，每项追加一个相同 ID 的 tool 消息，内容是 JSON 观察。失败验收的输出摘要、未验证提醒以 system 消息追加。下一步重复发送，包括旧回合的工具结果、此前检索及契约消息。`model_usage` 属于报告字段，不随消息回送。[会话实现](../../src/trace_agent/session.py)、[Provider](../../src/trace_agent/llm.py)
4. `max_steps` 约束单次 `send` 的模型步骤。没有输入 Token 预估、输出余量、上下文总额、分段配额、自动摘要或结构化裁剪。`read_file`、diff 默认各截取 12,000 字符，命令 stdout/stderr 各截 12,000，目录最多 500 项；搜索另有限额。子进程先收集输出再截取。写文件工具的参数、历史、检索文本总量不受统一上限约束。默认最多选 5 条记忆，单条正文没有注入 Token 上限。`clear_context` 手工将消息重置为系统提示，Session 的文件状态、报告与 SQLite 仍保留。[工具实现](../../src/trace_agent/tools.py)、[会话测试](../../tests/test_session.py)
5. 常规工具输出截断发生在构造 JSON 观察前，仍能保留 tool 消息和调用 ID。但系统没有在发起请求前检查整个消息组闭合。**本轮离线复现**：assistant 声明 ID `1,2`，第一项返回时取消，再 `send`，Mock 收到的下一条请求只有 ID `1` 的工具结果。已有取消测试覆盖停止执行，未验证后续请求的消息配对。真实 Provider 对这组消息的响应本轮未测。

## SQLite 中实际存在的内容

每次 `send` 分配新的 `task_id`。`MemoryNode` 含项目、任务、层、类型、正文、状态、置信度、创建时间、有效期、版本及 JSON 元数据。`projects/tasks/nodes/edges/entities/node_entities` 存关系，`nodes_fts` 存文本索引。单次 `put_node` 同事务更新节点和 FTS。任务结束、边、实体关联等跨多个短连接与事务；出错时 Service 打印警告并允许主流程继续，整次归纳没有原子提交或崩溃重放保证。[数据结构](../../src/trace_agent/memory/models.py)、[存储实现](../../src/trace_agent/memory/store.py)

| 层 | 写入与来源 | 实际边界 |
|---|---|---|
| L0 原始事件 | `begin_task` 写用户任务，工具执行前后分别写调用与结果，以 `PRODUCES` 和反向 `DERIVED_FROM` 配对。结束写最终回答、任务状态，以及 `finish_report` 提供的 acceptance 与本轮有效工具/文件证据 | 有序编号属于任务。局部替换和写入含哈希与 diff；读文件文本和命令输出是当时工具返回的截取版本。没有逐模型请求快照、全量推理消息、会话外部文件版本库或完整 prompt ledger |
| L1 原子事实 | 收尾时从 L0 工具结果生成代码修改、成功/失败命令、工具错误。`DERIVED_FROM` 指向原事件。命令、文件、测试、错误通过实体表关联 | 普通读文件、搜索没有派生出片段级记忆；shell 引起的改动不自动变成 L1 文件修改。命令 `verified` 可仅表示命令成功，工具错误的 `verified` 可表示错误确实发生。均不能直接解释为任务通过 |
| L2 任务摘要 | 每个允许归纳的任务产生一条情节，记录目标、修改文件、命令及终态。`SUMMARIZES/PART_OF` 连到 L1；另连用户任务、最终回答 L0 | 确定性模板，无跨任务语义合并。有报告时 `metadata.verified` 取契约是否 `accepted`。步数耗尽也可形成情节；`model_error/cancelled/acceptance_failed/verification_invalidated` 保留 L0、不提升 |
| L3 项目约定 | 当前专门保存通过有效工具证据的测试/验证命令，从 L3 回到 L1 命令，再回到 L0。由相同命令、步骤与有效哈希匹配修改，建立 `VERIFIES` | 仅实现命令约定。每任务的 L3 使用同一 `test-command` ID，任务内多条符合条件的命令可覆盖正文并累积来源边；跨任务的重复项仍在库里，仅检索展示时去重 |

`off` 不创建记忆服务；`trace` 写 L0 而不归纳、检索；`full` 写入、归纳、检索。`MemoryService.finish_report` 过滤到本交互轮次，独立 Contract 检查结果保存在 final L0；它不是模型发起的 `run_command`，不会自动派生同名 L1 命令或 L3 项目约定。旧式直接调用 `finish_task` 而不提供 evidence 时，仍走关键词式兼容逻辑。`tests/test_memory.py` 的部分正向图关系测试直接使用这一路径；Session 端另有 `test_task_acceptance.py` 的最终 L0 与防止错误提升用例。[记录器](../../src/trace_agent/memory/recorder.py)、[归纳器](../../src/trace_agent/memory/consolidator.py)、[服务](../../src/trace_agent/memory/service.py)、[记忆测试](../../tests/test_memory.py)

## 检索如何决定哪些内容进入下一轮

- 查询提取字母数字、路径符号或最多八个连续汉字，统一大小写与路径分隔符，去重并去掉短词。前 20 个词以带引号的 OR 查询 FTS5 `unicode61` 的 **content** 列。SQL 限定项目、active、L1–L3，按 `bm25` 升序，候选至多 `max(5 × limit, 20)`，默认 25。实体只为已有文本候选加分，不是独立召回通道。异常可直接得到空结果，调用方难以区分“无命中”和“查询失败”。
- 总分为 `0.45 × 1/(1+abs(rank)) + 0.20 × min(1,命中实体数/2) + 0.15 × verified + 0.10 × 层权重 + 0.10 × 时效 − 冲突惩罚`。层权重 L3/L2/L1 为 1/0.8/0.6；时效为 `1/(1+天数/30)`，无可用日期时 0.5。实体匹配取词交集或子串。SQL 先排除非 active，后续针对 `invalid/superseded` 的惩罚在普通路径不会触发。节点 confidence、valid_to 和当前文件内容均不进入评分。
- **方向问题已复现**。17 条控制文档中，等长的两条分别含 8 次和 1 次 `needle`，其他属性一致。FTS 原始值 −3.4904 与 −1.8245，SQL 将前者排首；合成分分别为 0.2602 与 0.3193，最终次序翻转。该结果证明词法分方向问题；是否影响真实任务成功率仍需消融。
- 按总分降序、node ID 破同分；L3 按 `(node_type, casefold(command 或正文))` 去重后取前 `limit`。对候选沿 `DERIVED_FROM/SUMMARIZES` 广度优先回溯，设置 20 个节点的外循环条件，单次展开多子边可能超过 20。`VERIFIES` 不在该回溯路径。模型拿到选中节点的 ID、验证标签、三位小数分数、正文以及最多 3 个 L0 ID；TaskReport 另给选中结果的实体和轨迹。文件定位依赖工具参数、diff、哈希或正文，尚无稳定的文件版本加行区间索引。[检索器](../../src/trace_agent/memory/retriever.py)、[格式化](../../src/trace_agent/memory/models.py)

## 身份、时效及可观测性

**已复现的两项数据一致性缺口**。在 ext4 建 `Project` 与 `project` 并指定同一个 SQLite 库，两者得到相同 project ID；在前者产生记忆后，后者查询召回 4 条。原因是规范化后的绝对路径无条件 `casefold()` 再作 SHA-1 截断。默认每工作区独立库会缩小影响，共享库时会暴露。相同路径不同 Session 则有意共享长期记忆，消息历史、运行预算与报告在各 Session 内存中独立；SQLite 的 tasks 表没有 session ID。同路径更换分支或重建项目也没有仓库版本维度。

在同一探针中，`alpha.py` 编译成功后从外部改成语法错误，重开服务，召回的 L1 code_change 和 L3 命令仍携带 `verified=true`。Runtime 会对**当前任务**重新核对快照，但历史节点没有自动失效、重新验证或冲突消解。schema 预留的 `valid_from/valid_to/version` 未形成生产写入与读取策略。跨任务重复命令和冲突摘要可共同占用窗口。这个实验没有证明模型一定服从旧记忆。[本地服务](../../src/trace_agent/memory/service.py)、[当前证据规则](P02_TASK_ACCEPTANCE.md)

**当前可观测**：完整 `TaskReport` 在内存中给出本轮检索的选中条目与 `as_context()` 文本、结构化证据、工具序列和逐步响应 usage；运行 trace 会输出选中条目。现有 SQLite 不记录所有候选、原始 BM25、各项加分、淘汰/去重原因、最终发送 prompt 的逐段开销与摘要映射。`model_usage` 在请求结束后才得到，失败可为 null；不能据此反推记忆本身节约了多少 Token。已有跨任务演示证明能召回，未建立记忆的配对收益基线。

**下一阶段待检验假设**：修正词法方向与时效过滤可改善有效证据的排名；准确记忆可减少相同文件的重复搜索，也可能因注入增加总输入。三项真实收尾任务各从空库开始，不能回答记忆收益问题。实验与分层指标见 [P0.3 实施方案](P03_IMPLEMENTATION_PLAN.md)。本轮四个复现实验仅写仓库外临时库，脚本与读数位于本机实验目录的 `audit.py` 和 `audit/observations.json`，未修改产品代码。

## P0.3 实施后复核（2026-12-04）

本节以已提交的 `50724c8` 为比较基线。以上各节保留开发前事实。P0.2 的订单、计算器、分摊三个真实任务均已通过独立评分，14 次真实请求全部成功。三个任务首次契约检查均通过。真实模型从失败契约恢复和新上下文策略的效果仍待单独实验。[真实验收记录](P02_REAL_MODEL_ACCEPTANCE.md)

| 原源码位置与触发条件 | 原来可观察的影响 | 本轮决定及复现入口 |
|---|---|---|
| `session._send` 每步传递整个 `messages`，含上一轮召回、契约、回答和所有工具组 | 连续 12 轮读取不同日志，末段请求峰值 157,065 估算单位。对同一路径反复读取，重复正文按轮重新发送 | 由 `context.build_context` 每步生成请求视图，原历史与报告仍可查阅。`context_replay.py --compare` 分别有重复与无重复的控制组 |
| `ToolRuntime.read_file/run_command/_change_result` 在返回前截首段 | 相同前缀之后的版本变化不可见，命令最后的失败和源码位置可能丢失，重新运行命令可能产生新的观察 | 超出工具展示范围时保存原 JSON；命令返回首段、诊断及尾段，保留退出码和超时。长行搜索记录原行和原行号。`test_duplicate_read_uses_content_version_even_beyond_tool_prefix` 和 `test_long_log_keeps_diagnostic_and_pages_are_exact_and_scoped` |
| `session._send` 在同一批调用中途响应取消 | 下轮请求可能缺已声明 ID 的 tool 消息 | 未执行的剩余调用附上明确的取消观察，记录中不增加实际工具执行。每次组装核对一组内 ID 的唯一性和一一对应。`test_cancel_closes_group_without_executing_other_requests` |
| `MemoryService.retrieve` 返回排名靠前的整条文本，Session 旧消息长期保留 | 单条过长记忆可以挤压主任务，多轮反复注入过时召回 | 每次 `send` 仍检索一次。本轮按需逐条录取，记录选中与超限的排名下标，可与 `TaskReport.memory_evidence` 对齐；下一轮重新检索。`test_memory_admission_preserves_rank_and_expires_previous_injection` |
| `OpenAIModelClient.complete` 无输出上限，`TaskReport.model_usage` 只在返回后可知 | 在发送前不能判断目标与契约是否放得下，也无法把估算误差归属到具体请求 | 同一预算对象贯通 `Settings`、Provider 和 Session。必要信息超过预算时在本地结束，保留待验收状态。`test_budget_stop_precedes_provider_and_contract_stays_pending` |

### 每步输入及其生命周期

`Settings.from_env → create_session → AgentSession.send → MemoryService.retrieve → build_context → ModelClient.complete → ToolRouter/ContractRun → RuntimeState → 下一次 build_context → TaskReport`。原消息记录与 `ToolExecution` 是观察来源。当前契约及运行状态在构造请求时从调用方契约和 Runtime 重新生成。验收器仍独立读取当前工作区。`clear_context` 清理消息，未完成契约原始目标、尝试次数和 Runtime 文件证据仍在当前 Session 内。[会话实现](../../src/trace_agent/session.py)

- **计量。** `ContextBudget(window, output, margin)` 校验输入余量大于零。默认单步可用 30,464。估算器对紧凑、保留 Unicode 的 JSON 逐 UTF-8 字节计数，每条消息和 schema 列表各加 4，另计请求封装 8。相同方法同时用于预算选择和前后对照。它是未知分词器的保守代理，实际编码、服务端模板和 schema 开销依供应商而异。适配器在请求中传 `max_completion_tokens`，构造注入的 OpenAI client 仍支持离线传输测试。P0.2 的账本有真实 usage，但缺当时完整请求文本，无法据它校准新估算器。
- **必要项。** 系统规则、原契约目标与当前用户消息、允许文件和验收节点、最新契约失败原因与已用尝试数、累计修改文件、待验证集合及当前/失效证据引用优先。当前最后一个交互组、当前反馈、最近的相关失败工具组也优先。证据引用带文件、哈希、来源轮次/步骤、类型和有效位，完整检查结果仍在原报告里。预算不足返回 `context_budget_exceeded`，该步没有 Provider 调用。
- **可选项。** 按新到旧尝试本轮历史，其后是本轮召回，再考虑先前会话轮次。容量根据当步已选内容计算。只在需要时缩小工具正文或移出整个历史组，发送顺序恢复为原先时序。保留组的工具参数和 ID 逐字保留。先前尝试、代码观察、旧失败及旧目标都能从历史索引的分页引用取回；当前最新失败直接出现在上下文里。开放任务的早期自然语言要求依赖历史或回读，调用方明确的验收规则应进入 `TaskContract`。
- **观察与引用。** SHA-256 标识不可变观察，按完整结果区分同路径的版本；源工具已经压缩时，摘要内还含完整原文引用。新工具 `read_observation(ref, offset=0, length=1000)` 返回原 JSON 的字符页、下一偏移，单页最多 4,000 字符。引用仅在本 ToolRuntime 的登记集合里解析。默认私有系统临时目录按需建立，路径可从 `session.observations.directory` 获得。普通工具保留原有搜索结果数等工作上限。已展示内容、原观察与模型实际输入分别计量。分页不重新执行命令，也不修改当前工作区。[工具](../../src/trace_agent/tools.py)、[观察存储](../../src/trace_agent/observations.py)
- **报告。** `context_steps` 用 `step` 与 `model_usage` 关联。`by_source` 给出 schema、固定封装、系统、任务、契约、状态、反馈、工具参数消息、工具结果、历史和记忆估算。`retained`、`omitted_groups`、`tool_views`、`injected`、`omitted_memories` 说明选择。工具视图含位置、哈希、原始/工具返回/可见字节与原因。估算与已知 `actual_prompt_tokens` 分列，并记录有符号误差；缺失值为 null。`sent` 表示调用了 Provider 接口，无法反映 SDK 内部重试次数。元数据不含提示原文、凭据、代码或日志摘录。调用方主动读取的完整报告和归档含工作区内容，应按项目数据管理。[预算选择](../../src/trace_agent/context.py)、[报告](../../src/trace_agent/runtime.py)

### 仍有的边界

输入窗口有界；Session 仍保留完整历史和分步清单，构造请求时扫描历史。长期进程的 RAM、按内容寻址的临时文件总量、子进程捕获 stdout 的峰值均未设全局上限。归档没有 TTL、跨重启授权索引或 Checkpoint。保留最近失败和按需回读可以追踪证据，真实模型能否主动读对页面仍待验证。硬性窗口过小或单组工具参数特别大时会明确停止。协议检查会报告已经损坏的历史，不能自动修复任意外部注入的消息。真实供应商对输出参数的支持和估算偏差须逐线路检验。

Memory 的节点写入、边、BM25 方向、同库项目路径大小写和文件变化后历史 `verified` 的含义仍以本报告前半部为准。本轮只改变从检索排名到实际请求的选择、元数据日志以及上下文异常结束时 L0 的收尾。没有迁移已有 SQLite 数据。下一阶段先解决项目隔离和证据资格，再比较排序与跨会话收益。[P0.4 计划](P03_IMPLEMENTATION_PLAN.md)

### 检查点增量复核

继承 `b4a80c1` 上的 P0.3 工作区后，实测发现两处边界问题。第一，诊断摘录原先从匹配行的开头截取。编译器在同一长行的中段写出 `src/parser.py:248: error expected int` 时，首段、所谓诊断段和尾段都可能没有该位置。现在以匹配位置为中心，保留其前面的路径及后面的原因，原文仍可按引用回读。第二，Chat Completions SDK 异常正文可能包含网关回显的凭据。原路径将正文带入模型错误、后续历史和记忆。适配器现在只导出异常类型或数值 HTTP 状态。用合成凭据检查了 trace、历史、序列化报告和 SQLite。完整工作区观察和用户主动提供的文件内容仍属原始证据，其保管范围见上节。

Memory 入参使用 `RecallCandidate(text, node_id, source_ids)`，由原有 `as_context()` 和 `as_evidence()` 构造。选入整条时保留原文本；超限时，对有 L0 来源的候选尝试放入带节点、最多三个来源 ID 和不可变分页引用的摘录，连摘录也放不下就记录 `omitted_budget`。缺少可追溯来源的超长兼容项沿用原有跳过逻辑。`context_steps.memory_views` 逐候选提供 rank、节点/来源 ID、支出和处理结果，可以回查原报告的 `memory_evidence`。这里的候选是检索器返回的有序结果，SQL 原始候选池与 BM25 排序权重仍属 P0.4。新回归用真实的临时 SQLite 库写入、召回并分页还原长 L3 记录，核对来源均为 L0。
