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
